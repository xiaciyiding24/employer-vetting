"""招聘真实性专项分析：JD 与现实的落差、HR 行为模式、招转培特征与面签前自检清单。

这一层解决的是「这家公司的岗位到底是不是真在招人」以及「面试官想从我这里拿走什么」：
  - JD 侧：薪资区间跨度异常、薪资面议、岗位长期挂网、岗位名与实际内容不符。
  - 现实侧：把在职/离职者自述的实际薪资与 JD 标注薪资做差，差值必须有出处。
  - HR 行为：要求带方案来、索要前公司数据/客户名单、收取各种费用、付费内推、扣押证件。
  - 招转培：以「包就业」为饵收培训费、贷款培训、实训垫资。

反编造：没有 JD 文本就不做落差判断；抽不到实际薪资就不写差额；
所有阈值（如区间跨度 2 倍）都是本模块明示的经验值，带 verify_needed=true。
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from models import Evidence
from utils import (
    clean_text, evidence_text, get_logger, load_config, load_legal_reference, money_range,
    parse_date_loose, safe_float,
)

from dimension_detectors import format_money, money_near
from salary_analysis import collect_salary_signals

logger = get_logger("recruitment")

# 经验阈值：本模块自定，用途仅为「触发一次人工核对」，不作为违法认定。
SPAN_RATIO_THRESHOLD = 2.0
SALARY_GAP_THRESHOLD = 0.25
PERMANENT_POST_DAYS = 90

_FEE_KEYS = ("培训费", "学费", "押金", "保证金", "服装费", "体检费", "报名费", "建档费",
             "材料费", "工服押金", "住宿押金", "考证费", "实训费", "垫付")
_HR_SCHEME_KEYS = ("带方案来", "带完整方案", "做个方案再来", "先出方案", "出方案", "面试作业", "试稿", "测试题带真实数据",
                   "把之前的项目数据发我", "前公司后台截图", "客户名单", "供应商名单", "报价单",
                   "运营数据", "私域账号", "账号密码")
_PAID_REFERRAL_KEYS = ("付费内推", "内推收费", "保offer", "保offer协议", "求职服务", "背景提升",
                       "保录取", "内推名额")
_FAKE_POST_KEYS = ("挂岗不招", "挂着不招", "一直挂着", "常年招聘", "一直在招", "招满还挂",
                   "刷kpi", "招聘kpi", "收集简历", "拓展渠道", "岗位已下线还在挂")
_JOB_MISMATCH_KEYS = ("名义岗位", "挂着算法岗", "实际做销售", "面的是运营做的是客服", "岗位不符",
                      "工作内容与jd不符", "title是", "说是管培其实")
_RECRUIT_TO_TRAIN_KEYS = ("招转培", "岗前培训", "实训", "包就业", "培训后推荐就业", "培训贷",
                          "助学贷款培训", "从工资扣培训费", "先学后付", "学费分期", "没经验先培训")
_ID_RETENTION_KEYS = ("扣押身份证", "身份证原件", "证件原件", "毕业证原件", "学位证原件", "收走身份证")
_PRIVACY_KEYS = ("婚育计划", "打算什么时候生孩子", "有没有男朋友", "是否单身", "父母做什么",
                 "计划生育", "二胎")


def _text(item: Evidence) -> str:
    return evidence_text(item, max_length=3000)


def _as_text(payload: Any) -> str:
    if payload is None:
        return ""
    if isinstance(payload, str):
        return clean_text(payload, max_length=3000)
    if isinstance(payload, dict):
        parts: List[str] = []
        for key in ("title", "岗位", "职位", "company", "公司", "salary", "薪资", "工资",
                    "jd", "description", "描述", "content", "text", "url", "posted_at", "发布时间"):
            value = payload.get(key)
            if isinstance(value, (str, int, float)) and str(value).strip():
                parts.append(str(value).strip())
        return clean_text(" ".join(parts), max_length=3000)
    if isinstance(payload, Evidence):
        return _text(payload)
    return clean_text(str(payload), max_length=3000)


def _first_recruitment_text(evidence: Sequence[Evidence]) -> str:
    """没传 JD 时，退而用招聘来源的第一条证据正文当作 JD 文本；找不到就返回空串。"""
    from models import SOURCE_RECRUITMENT

    for item in evidence or []:
        if item is not None and item.source_type == SOURCE_RECRUITMENT:
            return _text(item)
    return ""


def parse_jd(jd: Any) -> Dict[str, Any]:
    """解析 JD：薪资区间、是否面议、发布时间。抽不到就留空，不猜。"""
    text = _as_text(jd)
    lo, hi = money_range(text)
    payload: Dict[str, Any] = {"raw": text, "monthly_low": lo, "monthly_high": hi,
                              "salary_text": "", "面议": any(k in text for k in ("面议", "薪资面谈", "面谈为准")),
                              "posted_at": None, "span_ratio": None, "parsed": lo is not None}
    if isinstance(jd, dict):
        payload["posted_at"] = parse_date_loose(jd.get("posted_at") or jd.get("发布时间") or jd.get("date"))
        salary_text = jd.get("salary") or jd.get("薪资") or ""
        if salary_text:
            payload["salary_text"] = clean_text(str(salary_text), max_length=60)
            sub_lo, sub_hi = money_range(str(salary_text))
            if sub_lo:
                payload["monthly_low"], payload["monthly_high"] = sub_lo, sub_hi
                payload["parsed"] = True
    if lo and hi and lo > 0:
        payload["span_ratio"] = round(hi / lo, 2)
    return payload


def jd_reality_gap(jd: Any, evidence: Sequence[Evidence]) -> Dict[str, Any]:
    """JD 标注与证据自述的实际薪资落差，加上区间异常/面议/岗位不符信号。"""
    parsed = parse_jd(jd)
    findings: List[Dict[str, Any]] = []
    missing: List[str] = []
    signals = parsed["raw"]

    if not signals.strip():
        missing.append("JD 文本（未提供岗位描述，无法做落差比对）")

    ratio = parsed.get("span_ratio")
    if ratio and ratio >= SPAN_RATIO_THRESHOLD:
        findings.append({
            "issue": "薪资区间跨度异常",
            "detail": f"JD 标注约 {parsed['monthly_low']:,.0f}–{parsed['monthly_high']:,.0f} 元，"
                      f"上限是下限的 {ratio:g} 倍。跨度过大通常意味着以低档面试、以高档撑门面，"
                      f"实际多落在下区间；也可能把绩效/提成/补贴混入区间。",
            "evidence_id": "user_jd", "threshold": SPAN_RATIO_THRESHOLD,
            "verify_needed": True,
            "action": "面试直接确认『固定底薪是多少、绩效与提成的计算规则、是否有书面确认』。",
        })
    if parsed["面议"]:
        findings.append({
            "issue": "薪资面议",
            "detail": "JD 不给区间是面试后期压价的常见前置动作，也让人无法判断是否被压薪。",
            "evidence_id": "user_jd",
            "action": "先要到书面区间再决定是否进入下一轮；口头『肯定高于某数』不写入合同即无法主张。",
        })
    if not parsed["parsed"] and not parsed["面议"] and signals.strip():
        missing.append("JD 薪资区间（文本中没有可解析的薪资数字）")

    mismatch = [k for k in _JOB_MISMATCH_KEYS if k in signals.lower()]
    if mismatch:
        findings.append({
            "issue": "岗位名称与实际内容可能不符",
            "detail": f"JD 或描述中出现『{mismatch[0]}』这类表述，需在面试中确认岗位真实内容、考核口径与汇报线。",
            "evidence_id": "user_jd",
            "action": "要求写出岗位职级、KPI 与团队分工；口头承诺写入 offer 备注。",
        })

    actual = collect_salary_signals(list(evidence or []))
    gaps: List[Dict[str, Any]] = []
    low = safe_float(parsed["monthly_low"])
    if low:
        for signal in actual:
            value = safe_float(signal.get("monthly"))
            if not value or value <= 0:
                continue
            if value < low * (1 - SALARY_GAP_THRESHOLD):
                gap = round((low - value) / low, 3) if low else None
                gaps.append({
                    "jd_monthly_low": low, "reported_monthly": value, "gap_ratio": gap,
                    "evidence_id": signal.get("evidence_id"), "platform": signal.get("platform"),
                    "quote": signal.get("quote"),
                })
    if gaps:
        findings.append({
            "issue": "JD 薪资高于在职/离职者自述",
            "detail": "按证据自述的实际月薪与 JD 下区间对比，明细见 gap_samples；"
                      "差额可能被算进了绩效、提成、补贴或年终奖。",
            "evidence_id": gaps[0]["evidence_id"], "gap_samples": gaps[:6],
            "threshold": SALARY_GAP_THRESHOLD,
            "action": "要求把薪资构成拆开写明：固定底薪 / 绩效比例 / 提成规则 / 年终奖是否写进合同。",
        })
    elif parsed["parsed"] and actual:
        missing.append("可对比的实际薪资（证据自述薪资未低于 JD 下区间，不构成虚标结论）")

    permanence = posting_persistence(list(evidence or []), jd=parsed["raw"])
    if permanence.get("signals"):
        findings.append(permanence["signals"][0])

    return {
        "jd": parsed,
        "findings": findings,
        "gap_samples": gaps,
        "permanence": permanence,
        "insufficient_data": not findings,
        "missing": list(dict.fromkeys(missing)),
        "thresholds": {"span_ratio": SPAN_RATIO_THRESHOLD, "salary_gap": SALARY_GAP_THRESHOLD,
                       "permanent_post_days": PERMANENT_POST_DAYS,
                       "note": "阈值为本模块用于触发人工核对的经验值，不是法定标准。"},
    }


def posting_persistence(evidence: Sequence[Evidence], jd: str = "",
                        today: Optional[str] = None) -> Dict[str, Any]:
    """挂岗时长信号：文本明示『一直在招』，或同一岗位文本的日期跨度超过阈值。"""
    hits: List[Dict[str, Any]] = []
    dates: List[str] = []
    for item in evidence or []:
        body = _text(item)
        for key in _FAKE_POST_KEYS:
            pos = body.lower().find(key.lower())
            if pos >= 0:
                hits.append({"issue": "岗位长期挂网", "keyword": key, "evidence_id": item.id,
                             "detail": "长期挂岗常见于刷招聘 KPI、收集简历、维护雇主形象，或岗位其实早已招满。",
                             "quote": clean_text(body[max(0, pos - 24):pos + 30], max_length=80),
                             "action": "面试可问『这个岗位空缺多久、上一个人为什么走』；答不出即需警惕。"})
                break
        stamp = parse_date_loose(item.published_at) if item.published_at else None
        if stamp:
            dates.append(stamp)
    span_days = None
    if len(dates) >= 2:
        from datetime import datetime

        try:
            span_days = abs((datetime.strptime(max(dates), "%Y-%m-%d")
                             - datetime.strptime(min(dates), "%Y-%m-%d")).days)
        except ValueError:
            span_days = None
    if span_days and span_days >= PERMANENT_POST_DAYS:
        hits.append({"issue": "同一主体的岗位证据跨度较长",
                     "detail": f"相关证据日期跨度约 {span_days} 天（≥{PERMANENT_POST_DAYS} 天），"
                               f"若岗位描述未变，属『长期挂岗』信号。",
                     "evidence_id": "date_span", "action": "确认岗位是否为常备编制；问清招聘原因（新增/顶替）。"})
    return {"signals": hits, "date_span_days": span_days, "dated_evidence": len(dates),
            "note": "证据日期跨度只能说明发帖时间分布，不能直接等同于岗位挂网时长。"}


def hr_behavior_patterns(evidence: Sequence[Evidence], extra: Any = None) -> Dict[str, Any]:
    """识别 HR/面试官的行为模式：套方案、要数据、收费、付费内推、扣证件、问隐私。"""
    bodies: List[Tuple[str, str]] = [("user_input", _as_text(extra))]
    for item in evidence or []:
        bodies.append((item.id, _text(item)))
    out: Dict[str, List[Dict[str, Any]]] = {
        "scheme_extraction": [], "data_request": [], "fee_collection": [],
        "paid_referral": [], "document_retention": [], "privacy_probing": [],
        "recruit_to_train": [],
    }
    fee_amounts: List[float] = []
    seen: set = set()
    for label, keyword, bucket in _HR_PATTERNS:
        for evidence_id, body in bodies:
            if not body:
                continue
            pos = body.lower().find(keyword.lower())
            if pos < 0:
                continue
            # 同一条证据的同一个桶只记一次，避免 hit_count 被关键词数量灌水
            key = (bucket, evidence_id)
            if key not in seen:
                seen.add(key)
                out[bucket].append({"pattern": label, "keyword": keyword, "evidence_id": evidence_id,
                                    "context": clean_text(body[max(0, pos - 26):pos + 40], max_length=90)})
            if bucket == "fee_collection":
                for amount in money_near(body, pos, radius=20):
                    fee_amounts.append(amount)
    triggered = {k: v for k, v in out.items() if v}
    return {
        "patterns": triggered,
        "fee_amounts_cny": sorted(set(fee_amounts)),
        "fee_amount_text": format_money(max(fee_amounts)) if fee_amounts else "",
        "risk_flags": _pattern_risk_flags(triggered),
        "insufficient_data": not triggered,
        "missing": [] if triggered else ["HR/面试官行为描述（证据与补充文本中没有可识别的行为）"],
        "note": "同一段文本可能同时命中多个模式（例如既要方案又问婚育），分类不互斥。",
    }


# (展示名, 关键词, 归入桶)
def _build_patterns() -> List[Tuple[str, str, str]]:
    """(模式名称, 关键词, 归类桶) 三元组表。"""
    groups = [
        ("套取方案/试稿", "scheme_extraction",
         ("带方案来", "带完整方案", "做个方案再来", "先出方案", "出方案", "写方案", "做方案",
          "方案来面试", "面试作业", "试稿", "笔试题")),
        ("索要前公司数据", "data_request",
         ("把之前的项目数据发我", "前公司后台截图", "客户名单", "供应商名单", "报价单",
          "运营数据", "私域账号", "账号密码")),
        ("以招聘名义收费", "fee_collection", _FEE_KEYS),
        ("付费内推/保offer", "paid_referral", _PAID_REFERRAL_KEYS),
        ("扣押证件", "document_retention", _ID_RETENTION_KEYS),
        ("追问婚育等隐私", "privacy_probing", _PRIVACY_KEYS),
        ("招转培特征", "recruit_to_train", _RECRUIT_TO_TRAIN_KEYS),
    ]
    out: List[Tuple[str, str, str]] = []
    for name, bucket, keywords in groups:
        for keyword in keywords:
            out.append((name, keyword, bucket))
    return out


_HR_PATTERNS: List[Tuple[str, str, str]] = _build_patterns()

_PATTERN_LEGAL = {
    "scheme_extraction": ["copyright_law_3", "anti_unfair_competition_law_9", "hr_market_regulation_24"],
    "data_request": ["anti_unfair_competition_law_9"],
    "fee_collection": ["labor_contract_law_9", "network_recruitment_regulation_15"],
    "paid_referral": ["network_recruitment_regulation_15", "hr_market_regulation_24"],
    "document_retention": ["labor_contract_law_9"],
    "privacy_probing": ["employment_promotion_law_3"],
    "recruit_to_train": ["labor_contract_law_9", "network_recruitment_regulation_15"],
}

_PATTERN_ACTION = {
    "scheme_extraction": "只给脱敏方法论与公开作品；交付材料写明「仅供面试评估，未经授权不得使用」。",
    "data_request": "前公司数据/客户名单属商业秘密，提供会让你承担连带风险；一律拒绝。",
    "fee_collection": "用人单位招用劳动者不得扣押证件、不得要求提供担保或收取财物；已付的费用保留凭证要求退还并投诉。",
    "paid_referral": "付费内推不受劳动法保护，多为信息差生意；已付款可走消费者渠道与平台举报。",
    "document_retention": "扣押身份证违法，可当场要求返还并向劳动监察投诉（12333），必要时报警。",
    "privacy_probing": "婚育、生育计划等与岗位无关的提问可作为歧视线索记录，可向人社部门或工会反映。",
    "recruit_to_train": "以培训费/贷款换取 offer 属典型招转培；合同已签的尽快书面解除并保留付款凭证。",
}


def _pattern_risk_flags(triggered: Dict[str, List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    flags: List[Dict[str, Any]] = []
    for bucket, entries in (triggered or {}).items():
        if not entries:
            continue
        legal = [i for i in _PATTERN_LEGAL.get(bucket, [])]
        flags.append({
            "type": bucket, "hit_count": len(entries), "sample": entries[0],
            "evidence_ids": list(dict.fromkeys(e["evidence_id"] for e in entries)),
            "legal_basis": legal, "action_hint": _PATTERN_ACTION.get(bucket, ""),
            "verify_needed": bucket in ("fee_collection", "recruit_to_train"),
        })
    flags.sort(key=lambda f: -f["hit_count"])
    return flags


def recruit_to_train_traits(evidence: Sequence[Evidence], extra: Any = None) -> Dict[str, Any]:
    """招转培专项：培训费、贷款、包就业承诺、无经验门槛。"""
    bodies: List[Tuple[str, str]] = [("user_input", _as_text(extra))]
    for item in evidence or []:
        bodies.append((item.id, _text(item)))
    traits = {
        "收费或垫资": _FEE_KEYS + ("先学后付", "学费分期", "从工资扣培训费"),
        "贷款培训": ("培训贷", "助学贷款培训", "教育分期", "签贷款协议"),
        "包就业承诺": ("包就业", "包分配", "培训后推荐就业", "保证入职", "不进不退款"),
        "低门槛引流": ("零基础", "无经验", "学历不限", "招学员", "实训生", "储备干部", "岗前实训"),
    }
    hits: List[Dict[str, Any]] = []
    for label, keys in traits.items():
        for evidence_id, body in bodies:
            for keyword in keys:
                pos = (body or "").lower().find(keyword.lower())
                if pos < 0:
                    continue
                hits.append({"trait": label, "keyword": keyword, "evidence_id": evidence_id,
                             "context": clean_text(body[max(0, pos - 26):pos + 40], max_length=90)})
                break
    amounts: List[float] = []
    for evidence_id, body in bodies:
        for key in ("培训费", "学费", "实训费", "垫付", "贷款"):
            pos = (body or "").find(key)
            if pos >= 0:
                amounts.extend(money_near(body, pos, radius=22))
    grouped: Dict[str, int] = {}
    for hit in hits:
        grouped[hit["trait"]] = grouped.get(hit["trait"], 0) + 1
    verdict = ""
    if "收费或垫资" in grouped and ("低门槛引流" in grouped or "包就业承诺" in grouped):
        verdict = "同时具备『收钱』与『低门槛/包就业』两类特征，符合招转培的典型组合，建议按虚假招聘处理。"
    elif "贷款培训" in grouped:
        verdict = "出现培训贷/教育分期，属高风险：以招聘名义诱导贷款，应立即停止并保留协议与付款凭证。"
    elif grouped:
        verdict = "存在单项特征，尚不足以认定为招转培，需结合是否收费判断。"
    return {
        "traits": grouped, "hits": hits[:10], "hit_count": len(hits),
        "amounts_cny": sorted(set(amounts)),
        "amount_text": format_money(max(amounts)) if amounts else "",
        "verdict": verdict,
        "insufficient_data": not grouped,
        "missing": [] if grouped else ["招转培特征词（文本中未出现培训收费/包就业等表述）"],
        "legal_basis": ["labor_contract_law_9", "network_recruitment_regulation_15"],
        "channels": channels_for("fake_recruitment"),
    }


def channels_for(dimension: str = "fake_recruitment") -> List[Dict[str, Any]]:
    """从法条库 remedy_channels 里按维度筛路径，不自行编造渠道。"""
    data = load_legal_reference() or {}
    out: List[Dict[str, Any]] = []
    for channel in data.get("remedy_channels", {}).get("channels") or []:
        applicable = [str(a) for a in (channel.get("applicable") or [])]
        if any(dimension in a or a == "所有" for a in applicable):
            out.append({"rank": channel.get("rank"), "name": channel.get("name", ""),
                        "cost": channel.get("cost", ""), "timeline": channel.get("timeline", ""),
                        "how": channel.get("how", "")})
    out.sort(key=lambda c: safe_float(c.get("rank")) or 99)
    return out


def official_links() -> Dict[str, str]:
    data = load_legal_reference() or {}
    links = data.get("official_links") or {}
    return {str(k): str(v) for k, v in links.items() if isinstance(v, str) and v.startswith("http")}


def pre_interview_checklist() -> List[Dict[str, Any]]:
    """面试前自检动作清单（可在对话里直接逐条核对）。"""
    return [
        {"step": "查主体", "how": "用公司全称在国家企业信用信息公示系统（gsxt.gov.cn）核对成立年限、"
                                  "参保人数、经营状态、行政处罚与经营异常名录。",
         "why": "参保人数据能暴露『宣称规模与实际用工主体』的缺口，外包/皮包公司多在此现形。",
         "link_key": "gsxt"},
        {"step": "查涉诉", "how": "中国裁判文书网 + 中国执行信息公开网按全称检索劳动争议、失信被执行人、限制消费。",
         "why": "批量劳动报酬/解除类案件是用工问题的硬证据。", "link_key": "court_document"},
        {"step": "看区间", "how": "JD 薪资跨度是否超过 2 倍、是否『面议』、是否与在职者自述不符。",
         "why": "跨度过大或面议是面试后期压价的常见前置动作。", "link_key": ""},
        {"step": "问空缺", "how": "追问岗位空缺多久、上一个人为什么走、汇报给谁、团队几人。",
         "why": "答不出或反复改口，通常是挂岗刷 KPI 或临时拼岗。", "link_key": ""},
        {"step": "守方案", "how": "面试作业只给脱敏方法论与公开作品，交付时写明未经授权不得使用，并保留带时间戳原稿。",
         "why": "创作作品的著作权归作者，套方案的核心风险是未经授权的商用。",
         "link_key": "", "legal_basis": ["copyright_law_3"]},
        {"step": "不交数据", "how": "拒绝提供前公司后台截图、客户名单、报价单、供应商信息。",
         "why": "可能构成侵犯商业秘密，风险由你个人承担。", "link_key": "",
         "legal_basis": ["anti_unfair_competition_law_9"]},
        {"step": "不交钱", "how": "任何培训费/押金/服装费/体检费/建档费一律拒付；已付保留收据。",
         "why": "用人单位不得要求劳动者提供财物担保，可责令退还并罚款。", "link_key": "",
         "legal_basis": ["labor_contract_law_9"]},
        {"step": "证件不离手", "how": "身份证原件不被收走，复印件注明用途；扣押证件当场要求返还并可报警。",
         "why": "扣押证件是限制离职与追责的常见手段。", "link_key": "",
         "legal_basis": ["labor_contract_law_9"]},
        {"step": "看工时", "how": "问清上下班时间、周末安排、加班是否有报酬或补休，并要求写进合同。",
         "why": "『弹性』『自愿加班』不免除法定加班费义务。", "link_key": "",
         "legal_basis": ["labor_law_41", "labor_law_44"]},
        {"step": "留痕迹", "how": "面试后当天记录时间、地点、面试官姓名与提问要点，保存群聊与邮件。",
         "why": "后续主张歧视、套方案、口头承诺时，这些都是可用的第一手证据。", "link_key": ""},
    ]


def analyze(evidence: List[Evidence], jd: Any = None, hr_messages: Any = None,
            config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """招聘真实性专项总入口。"""
    cfg = config or load_config()
    items = list(evidence or [])
    gap = jd_reality_gap(jd if jd is not None else _first_recruitment_text(items), items)
    behavior = hr_behavior_patterns(items, extra=hr_messages)
    training = recruit_to_train_traits(items, extra=hr_messages)
    persistence = gap.get("permanence") or {}

    red_flags: List[str] = []
    if training.get("traits"):
        red_flags.append("招转培特征命中：" + "、".join(sorted(training["traits"])))
    if behavior.get("patterns", {}).get("fee_collection"):
        red_flags.append("以招聘名义收费")
    if behavior.get("patterns", {}).get("document_retention"):
        red_flags.append("扣押证件")
    if behavior.get("patterns", {}).get("data_request"):
        red_flags.append("索要前公司数据/商业秘密")
    if any(f.get("issue") == "薪资区间跨度异常" for f in gap.get("findings") or []):
        red_flags.append("JD 薪资区间异常")
    if any(f.get("issue") == "薪资面议" for f in gap.get("findings") or []):
        red_flags.append("薪资面议")
    if persistence.get("signals"):
        red_flags.append("岗位长期挂网")

    missing = list(dict.fromkeys((gap.get("missing") or []) + (behavior.get("missing") or [])
                                 + (training.get("missing") or [])))
    return {
        "jd_gap": gap,
        "hr_patterns": behavior,
        "recruit_to_train": training,
        "posting_persistence": persistence,
        "red_flags": red_flags,
        "checklist": pre_interview_checklist(),
        "channels": channels_for("fake_recruitment"),
        "official_links": official_links(),
        "evidence_count": len(items),
        "insufficient_data": not gap.get("findings") and not behavior.get("patterns")
                             and not training.get("traits"),
        "missing": missing,
        "notes": [
            "本模块只判断『招聘行为是否可疑』，不认定违法；认定需以书面材料、付款凭证与官方渠道核查为准。",
            "JD 缺失时不做薪资落差判断，只跑证据侧的长期挂岗与招转培特征。",
        ],
        "disclaimer": ("结论依赖发帖自述与用户提供的 JD/聊天文本，可能断章取义；"
                       "同名或加盟/关联主体可能共用招聘账号，判定前请以全称与平台职位链接复核。"),
    }


def _first_recruitment_text(items: Sequence[Evidence]) -> str:
    for item in items or []:
        if item.source_type == "recruitment":
            return _text(item)
    return ""


__all__ = [
    "analyze", "parse_jd", "jd_reality_gap", "posting_persistence", "hr_behavior_patterns",
    "recruit_to_train_traits", "pre_interview_checklist", "channels_for", "official_links",
    "SPAN_RATIO_THRESHOLD", "PERMANENT_POST_DAYS",
]
