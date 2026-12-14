"""工时与加班专项分析：把「有 996 这个词」变成可核验的工时口径与违法性结论。

本模块只做工时维度的深挖：识别工作制形态、推算周工时、对照《劳动法》第36/41/44 条
与最高法 996 典型案例，并给出加班费主张的计算口径。分数仍由 core.risk_scoring 负责。

反编造约定：
  - 周工时只有在证据里能抽到「每日小时数 × 每周天数」或命中文本本身带有公认口径
    （如 996 = 早9晚9六天）时才给数值，并且必须写出推算假设（assumptions）。
  - 抽不到就返回 insufficient_data，绝不用「互联网大厂普遍 11 小时」这类常识填充。
  - 加班费估算需要计算基数与时长；缺任一输入都只给公式和缺失清单，不给数字。
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from models import Evidence
from utils import clean_text, evidence_text, get_logger, load_config, safe_float

logger = get_logger("overtime")

# 法定/规定口径。40 小时来自 1995 年《国务院关于职工工作时间的规定》，
# 《劳动法》第36 条原文为每周不超过 44 小时，实务按 40 小时掌握（见 legal_reference practical）。
STANDARD_WEEKLY_HOURS = 40.0
LABOR_LAW_WEEKLY_HOURS = 44.0
STANDARD_DAILY_HOURS = 8.0
MONTHLY_OVERTIME_CAP_HOURS = 36.0
DAILY_WAGE_DIVISOR = 21.75          # 月计薪天数，用于把月薪折成日工资
MONTHS_PER_YEAR = 12.0

OVERTIME_MULTIPLIERS: Dict[str, float] = {
    "workday": 1.5,
    "rest_day": 2.0,
    "statutory_holiday": 3.0,
}
_MULTIPLIER_LABEL = {
    "workday": "工作日延时 150%",
    "rest_day": "休息日 200%（可先补休）",
    "statutory_holiday": "法定节假日 300%（不可用补休替代）",
}

# ---------------------------------------------------------------------------
# 工作制形态表：nominal_weekly_hours 只在该形态本身有公认时间定义时填写
# ---------------------------------------------------------------------------

Schedule = Dict[str, Any]

SCHEDULE_TABLE: List[Schedule] = [
    {"type": "007", "label": "007（全年无休、随叫随到）",
     "patterns": [r"007", r"零到零一周七天", r"全年无休", r"365\s*天无休", r"没有休息日"],
     "nominal_weekly_hours": None,
     "detail": "007 意味着既无休息日也无时间边界，直接违反《劳动法》第41条每月加班不超过 36 小时的上限；"
               "《劳动法》亦要求每周至少休息一日（该条未收录进技能包法条库，故 legal_basis 不引条号，请核对官方文本）。",
     "action": "重点取证：排班表、值班群消息时间戳、节假日出勤记录。可主张加班费并据《劳动合同法》第38条解除。",
     "legal": ["labor_law_41", "supreme_court_996_case"]},
    {"type": "996", "label": "996（早9晚9、每周6天）",
     "patterns": [r"996", r"早9[点晚\-到至]\s*晚?9", r"九到九", r"上午九点到?晚上九点"],
     "nominal_weekly_hours": 72.0,
     "detail": "最高法与人社部 2021 年联合发布的典型案例已明确：996 严重违反延长工作时间上限的规定，"
               "公司规章制度中写 996 的条款无效，员工有权拒绝并主张加班费。",
     "action": "把公司制度截图/员工手册中关于工时的条款留存，这是认定制度无效的直接证据。",
     "legal": ["labor_law_36", "labor_law_41", "supreme_court_996_case"]},
    {"type": "995", "label": "995（早9晚9、每周5天）",
     "patterns": [r"995", r"早9[点晚\-到至]\s*晚?9.{0,6}(五天|5天|周5|做五)"],
     "nominal_weekly_hours": 60.0,
     "detail": "即便每周只上 5 天，每日 12 小时也远超标准工时，按第41条折算每月加班仍会突破 36 小时上限。",
     "action": "核对是否有加班费或补休；长期 995 通常同时命中工时与考核压力维度。",
     "legal": ["labor_law_36", "labor_law_41"]},
    {"type": "大小周", "label": "大小周（隔周单休）",
     "patterns": [r"大小周", r"大周小周", r"隔周单休", r"两周休?一?次周末"],
     "nominal_weekly_hours": None,
     "detail": "大小周等于每周平均 5.5 天，单休那一周的休息日被占用；休息日上班应给 200% 加班费或安排补休。",
     "action": "索要排班表确认大小周轮次，核对当月工资是否包含休息日 2 倍工资或已安排补休。",
     "legal": ["labor_law_44"]},
    {"type": "单休", "label": "单休（每周休息1天）",
     "patterns": [r"单休", r"每周[一1]休", r"周日?上班", r"周六上班", r"做六休一", r"一周工作六天", r"每周工作六天"],
     "nominal_weekly_hours": None,
     "detail": "每周工作 6 天本身不违法（法律只要求每周至少休息一日），但超出 8 小时/日、40 小时/周的部分"
               "必须按加班处理并支付加班费。",
     "action": "先算周工时是否超 40 小时；超出的部分要求按 150%/200% 支付或补休。",
     "legal": ["labor_law_36", "labor_law_44"]},
    {"type": "两班倒/长班", "label": "长时间班次（12 小时班/两班倒）",
     "patterns": [r"两班倒", r"三班倒", r"12\s*小时(?:班|工作制)", r"做一休一", r"上二休二", r"白班夜班"],
     "nominal_weekly_hours": None,
     "detail": "单班 12 小时的排班通常无法在标准工时内完成，超时部分属于加班；"
               "制造业常见的「综合计算工时制」需经劳动行政部门审批，未经审批仍按标准工时判定。",
     "action": "询问公司是否实行综合工时/不定时工时并取得人社部门审批文号；无审批则主张加班费。",
     "legal": ["labor_law_36", "labor_law_41", "labor_law_44"], "verify_needed": True},
    {"type": "弹性工作制", "label": "弹性/不定时工作制",
     "patterns": [r"弹性工作制", r"不定时工作制", r"弹性上班", r"自主安排工作时间", r"结果导向不限工时"],
     "nominal_weekly_hours": None,
     "detail": "「弹性」不等于「无上限」。不定时工作制必须经劳动行政部门审批才成立，"
               "未经审批的所谓弹性只是公司单方话术，超时部分仍受第41条上限约束。",
     "action": "要求出示不定时工作制的审批文件；日常仍被要求坐班/晚到的，按标准工时主张加班费。",
     "legal": ["labor_law_41", "supreme_court_996_case"]},
    {"type": "双休", "label": "双休/标准工时（正向信号）",
     "patterns": [r"双休", r"做五休二", r"每周工作五天", r"朝九晚六", r"早十晚七", r"不提倡加班"],
     "nominal_weekly_hours": 40.0,
     "detail": "双休且无明显超时描述属工时维度的正向证据。",
     "action": "仍可追问加班是否有审批与报酬，避免「双休但常态无偿加班」。",
     "legal": ["labor_law_36"], "polarity": "positive"},
]

# 加班费支付形态
_PAID_KEYS = ("加班费", "双倍工资", "调休", "调休抵扣", "打车报销", "餐补", "包薪", "工资已包含加班")
_UNPAID_KEYS = ("没有加班费", "不给加班费", "无偿加班", "义务加班", "加班费为零", "自愿加班",
                "不算加班", "不让打卡", "调休也不给", "奋斗者协议")

_DAILY_HOURS_RES = [
    re.compile(r"每?日\s*(\d{1,2}(?:\.\d+)?)\s*(?:个小?时|小时)"),
    re.compile(r"每天\s*(\d{1,2}(?:\.\d+)?)\s*(?:个小?时|小时)"),
    re.compile(r"工时\s*(\d{1,2}(?:\.\d+)?)"),
    re.compile(r"(\d{1,2}(?:\.\d+)?)\s*小时\s*(?:工作制|班次|上班|班)"),
]
_WINDOW_RES = [
    re.compile(r"早\s*(\d{1,2})\s*[点晚\-–~到至:：]+\s*(?:晚|夜)?\s*(\d{1,2})\s*点?"),
    re.compile(r"(\d{1,2})\s*[:：]\s*\d{0,2}\s*[-~–到至]\s*(\d{1,2})\s*[:：]?\s*\d{0,2}"),
    re.compile(r"(\d{1,2})\s*[-~–到至]\s*(\d{1,2})\s*点"),
]
_WEEK_DAYS_RES = [
    re.compile(r"每周(?:工作|上|做)?\s*(\d(?:\.\d)?)\s*天"),
    re.compile(r"一周(?:工作|上|做)?\s*(\d(?:\.\d)?)\s*天"),
    re.compile(r"做(\d)休(\d)"),
    re.compile(r"星期[五六日]至?\s*(?:也|都)?\s*(?:上班|加班|到岗)"),
]


def text_of(item: Evidence) -> str:
    return evidence_text(item, max_length=4000)


def _negative_items(evidence: Sequence[Evidence]) -> List[Evidence]:
    return [i for i in (evidence or []) if i and "overtime_996" in (i.dimensions or [])]


def _window_hours(start: int, end: int) -> Optional[float]:
    """把上下班时刻折成小时数。跨夜（如 10 到 2）按加 12/24 处理，取合理区间。"""
    if start is None or end is None:
        return None
    if not (0 <= start <= 23 and 0 <= end <= 23):
        return None
    span = end - start
    if span <= 0:
        span += 24
    if span > 16:                      # 明显抽错（如 9 到 6 其实是 9am-6pm）时放弃
        return None
    return float(span)


def extract_hours_signals(text: str) -> Dict[str, Any]:
    """从文本抽每日工时、上下班时间窗、每周天数三类信号。抽不到就是空。"""
    body = text or ""
    daily: List[float] = []
    for pattern in _DAILY_HOURS_RES:
        for match in pattern.finditer(body):
            value = safe_float(match.group(1))
            if value and 4 <= value <= 16:
                daily.append(round(value, 1))
    windows: List[Dict[str, Any]] = []
    for pattern in _WINDOW_RES:
        for match in pattern.finditer(body):
            try:
                hours = _window_hours(int(float(match.group(1))), int(float(match.group(2))))
            except (TypeError, ValueError):
                continue
            if hours:
                windows.append({"hours": hours, "raw": clean_text(match.group(0), max_length=24)})
    days: List[float] = []
    for pattern in _WEEK_DAYS_RES:
        for match in pattern.finditer(body):
            groups = [g for g in match.groups() if g]
            if len(groups) == 2 and "休" in match.group(0):
                try:
                    value = float(groups[0])
                except ValueError:
                    continue
            else:
                value = safe_float(groups[0]) if groups else None
            if value and 1 <= value <= 7:
                days.append(value)
    if re.search(r"全年无休|没有休息日|无休", body):
        days.append(7.0)
    if "大小周" in body:
        days.append(5.5)
    return {"daily_hours": sorted(set(daily)), "windows": windows, "weekly_days": sorted(set(days))}


def identify_schedules(items: Sequence[Evidence]) -> List[Dict[str, Any]]:
    """按形态表识别工作制。同一条证据可命中多个形态，全部保留并标注出处。"""
    out: List[Dict[str, Any]] = []
    seen: set = set()
    for item in items or []:
        body = text_of(item)
        low = body.lower()
        for entry in SCHEDULE_TABLE:
            for pattern in entry.get("patterns") or []:
                match = re.search(pattern, low, re.IGNORECASE)
                if not match:
                    continue
                key = (entry["type"], item.id, match.group(0))
                if key in seen:
                    continue
                seen.add(key)
                out.append({
                    "type": entry["type"],
                    "label": entry["label"],
                    "detail": entry["detail"],
                    "action": entry["action"],
                    "legal": list(entry.get("legal") or []),
                    "matched": clean_text(match.group(0), max_length=24),
                    "evidence_id": item.id,
                    "quote": clean_text(item.quote or body[max(0, match.start() - 30):match.end() + 30], max_length=180),
                    "nominal_weekly_hours": entry.get("nominal_weekly_hours"),
                    "polarity": entry.get("polarity", "negative"),
                    "verify_needed": bool(entry.get("verify_needed")),
                })
                break
    out.sort(key=lambda s: (s.get("polarity") == "positive", s.get("type") == "双休"))
    return out


def estimate_weekly_hours(items: Sequence[Evidence], schedules: Sequence[Dict[str, Any]] = ()) -> Dict[str, Any]:
    """推算周工时。三条路径：明示小时数×天数、时间窗×天数、形态自带公认口径。"""
    assumptions: List[str] = []
    basis: List[str] = []
    candidates: List[Tuple[float, str]] = []

    for item in items or []:
        signals = extract_hours_signals(text_of(item))
        daily = signals["daily_hours"]
        days = signals["weekly_days"]
        window_hours = [w["hours"] for w in signals["windows"]]
        if daily and days:
            value = round(max(daily) * max(days), 1)
            candidates.append((value, f"证据 {item.id}：每日约 {max(daily):g} 小时 × 每周 {max(days):g} 天"))
            assumptions.append(f"每日工时按 {max(daily):g} 小时、每周 {max(days):g} 天相乘（未扣午休，可能高估）")
        elif window_hours and days:
            value = round(max(window_hours) * max(days), 1)
            candidates.append((value, f"证据 {item.id}：{max(window_hours):g} 小时/天（来自时间窗）× {max(days):g} 天"))
            assumptions.append(f"按时间窗 {clean_text(signals['windows'][0].get('raw', ''), max_length=16)} 折算每日 {max(window_hours):g} 小时（未扣休息）")
        elif daily:
            value = round(max(daily) * 6.0, 1)
            candidates.append((value, f"证据 {item.id}：每日约 {max(daily):g} 小时，天数未写明"))
            assumptions.append("每周天数未写明，按 6 天保守推算（如实际双休应更低）")
        elif days:
            value = round(STANDARD_DAILY_HOURS * max(days), 1)
            candidates.append((value, f"证据 {item.id}：每周 {max(days):g} 天，每日工时未写明"))
            assumptions.append("每日工时未写明，按法定标准 8 小时/天推算")

    for entry in schedules or []:
        nominal = entry.get("nominal_weekly_hours")
        if nominal and entry.get("polarity") != "positive":
            candidates.append((float(nominal), f"形态「{entry.get('label', '')}」的公认时间口径（{entry.get('matched', '')}）"))
            assumptions.append(f"{entry.get('label', '')} 按公开定义折算为每周 {float(nominal):g} 小时")

    if not candidates:
        return {"estimated": None, "insufficient_data": True,
                "missing": ["每日工作小时数或每周工作天数（证据文本未给出）"],
                "basis": [], "assumptions": [],
                "note": "无可核验数字，本模块不输出工时估算，也不引用行业平均值。"}

    values = [v for v, _ in candidates]
    estimated = round(max(values), 1)
    monthly_ot = monthly_overtime_hours(estimated)
    exceeds = None
    if monthly_ot is not None:
        exceeds = monthly_ot > MONTHLY_OVERTIME_CAP_HOURS
    return {
        "estimated": estimated,
        "low": round(min(values), 1),
        "high": round(max(values), 1),
        "sources": [src for _, src in candidates],
        "basis": [src for _, src in candidates],
        "assumptions": list(dict.fromkeys(assumptions)),
        "standard_weekly_hours": STANDARD_WEEKLY_HOURS,
        "weekly_overtime_hours": round(max(0.0, estimated - STANDARD_WEEKLY_HOURS), 1),
        "monthly_overtime_hours": monthly_ot,
        "monthly_overtime_cap_hours": MONTHLY_OVERTIME_CAP_HOURS,
        "exceeds_36h_cap": exceeds,
        "insufficient_data": False,
    }


def monthly_overtime_hours(weekly_hours: Optional[float]) -> Optional[float]:
    """周超时折算为月加班小时：×52÷12。周工时缺失或不低于 40 时返回 None 或 0。"""
    weekly = safe_float(weekly_hours)
    if not weekly or weekly <= 0:
        return None
    excess = max(0.0, weekly - STANDARD_WEEKLY_HOURS)
    return round(excess * 52.0 / MONTHS_PER_YEAR, 1)


def legal_assessment(weekly: Dict[str, Any], schedules: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """把推算结果对齐到具体条文，输出可陈述的结论。"""
    out: List[Dict[str, Any]] = []
    types = {s.get("type") for s in schedules or []}
    if "996" in types or "007" in types:
        out.append({
            "conclusion": "公司制度或实际执行中的 996/007 已被最高法与人社部典型案例认定为违法，相关规章制度无效。",
            "legal_basis": ["supreme_court_996_case", "labor_law_41"],
            "employee_options": "可拒绝执行超时安排并要求支付加班费；以拒绝加班为由解雇属违法解除（2N）。",
        })
    estimated = safe_float((weekly or {}).get("estimated"))
    if estimated and estimated > LABOR_LAW_WEEKLY_HOURS:
        out.append({
            "conclusion": f"推算周工时约 {estimated:g} 小时，超过《劳动法》第36条每周 44 小时上限（现行标准 40 小时）。",
            "legal_basis": ["labor_law_36"],
            "employee_options": "超出部分即为加班，需协商并支付加班费。",
        })
    monthly_ot = safe_float((weekly or {}).get("monthly_overtime_hours"))
    if monthly_ot and monthly_ot > MONTHLY_OVERTIME_CAP_HOURS:
        out.append({
            "conclusion": f"折算月加班约 {monthly_ot:g} 小时，超过《劳动法》第41条每月 36 小时上限。",
            "legal_basis": ["labor_law_41"],
            "employee_options": "上限是强制性规定，不因员工「自愿」而免除；可主张加班费并向劳动监察投诉。",
        })
    if (weekly or {}).get("insufficient_data"):
        out.append({
            "conclusion": "现有证据不足以推算工时，不对是否超时作结论。",
            "legal_basis": [],
            "employee_options": "补充排班表、打卡记录或明确班次描述后重跑。",
        })
    return out


def overtime_pay_status(items: Sequence[Evidence]) -> Dict[str, Any]:
    """判断证据是否指向「加班不给钱」，并区分补休/报销类替代说法。"""
    unpaid: List[Dict[str, Any]] = []
    paid: List[Dict[str, Any]] = []
    substitute: List[Dict[str, Any]] = []
    for item in items or []:
        body = text_of(item)
        for key in _UNPAID_KEYS:
            pos = body.find(key)
            if pos >= 0:
                unpaid.append({"evidence_id": item.id, "term": key,
                               "context": clean_text(body[max(0, pos - 24):pos + 30], max_length=70)})
                break
        for key in ("加班费", "双倍", "调休"):
            pos = body.find(key)
            if pos >= 0 and not any(u["evidence_id"] == item.id for u in unpaid):
                paid.append({"evidence_id": item.id, "term": key,
                             "context": clean_text(body[max(0, pos - 24):pos + 30], max_length=70)})
                break
        if any(k in body for k in ("餐补", "打车报销", "包薪", "工资已包含加班")):
            substitute.append({"evidence_id": item.id,
                               "note": "以餐补/打车报销/包薪替代加班费，折算后时薪低于最低标准则约定无效"})
    return {"unpaid_signals": unpaid, "paid_mentions": paid, "substitute_practices": substitute,
            "has_unpaid_signal": bool(unpaid),
            "summary": ("证据显示存在加班不付报酬的表述" if unpaid
                        else "证据未直接说明加班是否支付报酬")}


def owed_overtime_pay(pay_base: Optional[Any] = None,
                      workday_hours: Optional[Any] = None,
                      rest_day_days: Optional[Any] = None,
                      statutory_holidays: Optional[Any] = None,
                      months: Optional[Any] = None) -> Dict[str, Any]:
    """按《劳动法》第44条给出加班费估算。缺输入只列缺失项，绝不代拟基数。"""
    formula = ("加班费 = 计算基数 ÷ 21.75 ÷ 8 × 倍数 × 加班时长；"
               "倍数：工作日延时 150%、休息日 200%（可先补休）、法定节假日 300%（不可补休替代）。")
    notes = [
        "计算基数通常按劳动合同约定的工资或实际正常工资口径，各地仲裁实践存在差异（有的不含加班费、奖金），"
        "需向当地劳动仲裁委或 12333 确认。",
        "用人单位对考勤记录与工资台账负举证责任（《劳动争议调解仲裁法》第2条所列争议范围内的证据规则），"
        "公司拒不提供时可能承担不利后果。",
    ]
    base = safe_float(pay_base)
    missing: List[str] = []
    if not base or base <= 0:
        missing.append("加班费计算基数（月薪，元）——本模块不代拟基数，需用合同或实发工资确认")
    has_any = any(safe_float(v) and safe_float(v) > 0 for v in (workday_hours, rest_day_days, statutory_holidays))
    if not has_any:
        missing.append("加班时长（工作日延时小时数 / 休息日天数 / 法定节假日天数，至少一项）")
    if not safe_float(months) or (safe_float(months) or 0) <= 0:
        missing.append("欠付期间月数")

    detail = {
        "formula": formula,
        "hourly_rate_basis": "基数 ÷ 21.75 ÷ 8",
        "multipliers": _MULTIPLIER_LABEL,
        "notes": notes,
        "inputs_required": ["pay_base", "workday_hours", "rest_day_days", "statutory_holidays", "months"],
        "legal_basis": ["labor_law_44", "labor_contract_law_85"],
    }
    if missing or not base:
        return {"estimate": None, "missing_inputs": missing, "formula": formula,
                "inputs_used": {}, "insufficient_data": True, **detail}

    hourly = base / DAILY_WAGE_DIVISOR / STANDARD_DAILY_HOURS
    parts: List[Dict[str, Any]] = []
    total = 0.0
    wd = safe_float(workday_hours) or 0.0
    rd = safe_float(rest_day_days) or 0.0
    sh = safe_float(statutory_holidays) or 0.0
    if wd > 0:
        amount = hourly * OVERTIME_MULTIPLIERS["workday"] * wd
        parts.append({"kind": "workday", "hours": wd, "multiplier": 1.5, "amount_cny": round(amount, 2)})
        total += amount
    if rd > 0:
        amount = hourly * OVERTIME_MULTIPLIERS["rest_day"] * rd * STANDARD_DAILY_HOURS
        parts.append({"kind": "rest_day", "days": rd, "multiplier": 2.0, "amount_cny": round(amount, 2)})
        total += amount
    if sh > 0:
        amount = hourly * OVERTIME_MULTIPLIERS["statutory_holiday"] * sh * STANDARD_DAILY_HOURS
        parts.append({"kind": "statutory_holiday", "days": sh, "multiplier": 3.0, "amount_cny": round(amount, 2)})
        total += amount
    period = safe_float(months) or 1.0
    low = total if period <= 1 else total / period
    high = total if period <= 1 else total
    return {
        "estimate": {
            "per_month_cny": round(low, 2),
            "period_total_cny": round(high, 2),
            "range_text": (f"约 {low:,.0f} 元/月" if period <= 1
                           else f"约 {low:,.0f} ~ {high:,.0f} 元（{period:g} 个月，取决于加班时长是按月还是累计口径）"),
            "detail": ("计算基数 {base:,.0f} 元 → 时薪约 {hourly:,.2f} 元（基数 ÷ 21.75 ÷ 8）；"
                       "各项明细见 parts。金额随输入的时长与月数线性变化，时长口径不同会得到不同结论。").format(
                           base=base, hourly=hourly),
            "parts": parts,
            "inputs_used": {"pay_base": base, "workday_hours": wd, "rest_day_days": rd,
                            "statutory_holidays": sh, "months": period},
        },
        "missing_inputs": [],
        "formula": formula,
        "insufficient_data": False,
        "verify_needed": True,
        **detail,
    }


def agreement_effectiveness() -> List[Dict[str, Any]]:
    """对「能不能用协议绕开加班义务」给确定答案。"""
    return [
        {"agreement": "弹性工作制 / 不定时工作制",
         "effective": "conditional",
         "conclusion": "只有经劳动行政部门审批实行不定时或综合计算工时的岗位才不受第41条时长上限约束"
                       "（综合工时仍要在周期内折算并支付加班费）。未经审批、只在劳动合同里写「弹性工作制」的，"
                       "不产生豁免效果，超时照样算加班。",
         "legal_basis": ["labor_law_41", "supreme_court_996_case"],
         "check": "要求公司出示人社部门批复文号与适用岗位名单。"},
        {"agreement": "自愿加班申请书 / 加班自愿声明",
         "effective": "no",
         "conclusion": "加班上限与安全健康属强制性规定，不能通过个人承诺放弃。"
                       "由单位安排、受益或默认要求的加班即为延长工作时间，声明不改变认定。",
         "legal_basis": ["labor_law_41", "labor_law_44"],
         "check": "保留排班指令、任务截止时间与考勤记录，用事实推翻「自愿」表述。"},
        {"agreement": "奋斗者协议（放弃加班费/年休假的协议）",
         "effective": "no",
         "conclusion": "以协议方式让员工预先放弃加班费、法定休假权利，因排除劳动者法定权利而无效；"
                       "最高法典型案例亦认定规章制度中的 996 条款无效。签署后仍可主张加班费。",
         "legal_basis": ["labor_law_44", "supreme_court_996_case", "labor_contract_law_85"],
         "check": "协议文本留存；主张时以考勤与工资流水证明实际出勤。"},
        {"agreement": "包薪制（约定工资已含加班费）",
         "effective": "conditional",
         "conclusion": "包薪并非当然无效，但折算后正常工作时间时薪不得低于当地最低工资标准，"
                       "且需明确拆分约定；否则超出部分仍应按第44条倍数另行支付。",
         "legal_basis": ["labor_law_44"],
         "check": "把月薪除以实际工时算时薪，与当地最低工资对比（内置快照需再核实）。",
         "verify_needed": True},
        {"agreement": "以调休替代全部加班费",
         "effective": "partial",
         "conclusion": "只有休息日加班可以先安排补休；工作日延时加班（150%）与法定节假日加班（300%）"
                       "不得以补休替代报酬。",
         "legal_basis": ["labor_law_44"],
         "check": "区分三类加班分别记账，核对补休是否只抵扣了休息日部分。"},
    ]


def analyze(evidence: List[Evidence], config: Optional[Dict[str, Any]] = None, city: str = "",
            pay_base: Optional[Any] = None, workday_hours: Optional[Any] = None,
            rest_day_days: Optional[Any] = None, statutory_holidays: Optional[Any] = None,
            months: Optional[Any] = None) -> Dict[str, Any]:
    """工时专项总入口。纯函数：只吃证据与显式输入，返回结构化结论字典。"""
    cfg = config or load_config()
    limit = int(((cfg or {}).get("report") or {}).get("max_evidence_per_dimension") or 12)
    items = _negative_items(evidence or [])
    schedules = identify_schedules(items or list(evidence or []))
    weekly = estimate_weekly_hours(items, schedules)
    pay = owed_overtime_pay(pay_base=pay_base, workday_hours=workday_hours,
                            rest_day_days=rest_day_days, statutory_holidays=statutory_holidays,
                            months=months)
    status = overtime_pay_status(items)

    notes: List[str] = [
        "工时推算依赖证据文本中的自述，可能包含发帖人主观感受；数值口径已写明假设，请按假设复核。",
        "本模块不做维度打分，加班维度的分数与否决由 core.risk_scoring.evaluate 计算。",
    ]
    if not items and schedules:
        notes.append("未命中 overtime_996 维度的负面证据，工作制描述仅作为背景信息列出。")

    missing: List[str] = []
    if weekly.get("insufficient_data"):
        missing.extend(weekly.get("missing") or [])
    if not schedules:
        missing.append("工作制形态（证据里没有可识别的班次/工时描述）")
    if not pay.get("estimate"):
        missing.extend(pay.get("missing_inputs") or [])

    return {
        "dimension": "overtime_996",
        "schedules": schedules[:limit],
        "weekly_hours": weekly,
        "overtime_pay": pay,
        "payment_status": status,
        "legal_assessment": legal_assessment(weekly, schedules),
        "mitigation": agreement_effectiveness(),
        "limits": {
            "standard_weekly_hours": STANDARD_WEEKLY_HOURS,
            "labor_law_weekly_hours": LABOR_LAW_WEEKLY_HOURS,
            "standard_daily_hours": STANDARD_DAILY_HOURS,
            "monthly_overtime_cap_hours": MONTHLY_OVERTIME_CAP_HOURS,
            "multipliers": _MULTIPLIER_LABEL,
            "legal_basis": ["labor_law_36", "labor_law_41", "labor_law_44", "supreme_court_996_case"],
        },
        "evidence_count": len(items),
        "evidence_ids": [i.id for i in items],
        "insufficient_data": bool(weekly.get("insufficient_data")) and not schedules,
        "missing": list(dict.fromkeys(missing)),
        "notes": notes,
        "disclaimer": ("工时结论基于证据文本自述与明示假设推算，未经考勤原始记录核验；"
                       "同名的不同公司、外包/派遣用工的工时口径可能不同，请以打卡记录与劳动合同为准。"),
    }


__all__ = [
    "analyze", "identify_schedules", "estimate_weekly_hours", "extract_hours_signals",
    "monthly_overtime_hours", "legal_assessment", "overtime_pay_status", "owed_overtime_pay",
    "agreement_effectiveness", "SCHEDULE_TABLE", "STANDARD_WEEKLY_HOURS",
    "MONTHLY_OVERTIME_CAP_HOURS", "OVERTIME_MULTIPLIERS",
]
