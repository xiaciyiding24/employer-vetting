"""面试反问清单生成：把已检出的风险转成可以在面试里问出口的问题。

问题的选取标准（三条都满足才进题库）：
  1. 面试官能回答——不问"你们是不是996"这种逼问式问题，对方只会给标准答案；
     改问"上个季度团队平均几点下班"，具体到可验证。
  2. 答案可对照——每个问题都附 check，告诉用户什么回答算危险信号。
  3. 不撕破脸——校招/社招都在评估期，问法必须专业中立，避免用户失去机会。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Union

from models import VettingReport
from text_analysis import dimension_meta
from formatting import as_report, negative_dimensions

#: 每个维度的面试问题 + 危险信号对照。危险信号写出来才有用，
#: 否则用户拿到了"我们节奏比较快"这种回答也不知道该不该担心。
QUESTION_BANK: Dict[str, List[Dict[str, str]]] = {
    "wage_arrears": [
        {"q": "薪资由哪几部分构成？绩效和提成在上一个季度的实际发放准时率如何？",
         "warn": "回避构成、说不出发放日、'看公司效益'"},
        {"q": "工资发放日是每月几号？遇节假日提前还是顺延？",
         "warn": "回答不固定、'一般月底'但又说现金流紧张"},
        {"q": "报销周期一般多久？有没有额度上限或需领导排队审批？",
         "warn": "报销拖半年以上，说明现金流或流程有问题"},
    ],
    "overtime_996": [
        {"q": "上一个项目节点期间，团队通常几点下班？是否有调休或加班费？",
         "warn": "'看项目节奏'且无调休/加班费——等于无偿加班"},
        {"q": "周末是否需要值班或 on-call？值班怎么补偿？",
         "warn": "常态周末值班且只给'餐补'"},
        {"q": "考勤怎么记录？打卡数据会作为绩效依据吗？",
         "warn": "打卡严格到分钟但下班不记——单向考核"},
    ],
    "abuse_oppression": [
        {"q": "团队内部的绩效反馈是定期一对一，还是会议公开点评？",
         "warn": "公开点名排名/罚站式复盘"},
        {"q": "如果我和直属领导意见不一致，通常怎么处理？",
         "warn": "'要服从安排'、'团队氛围就是直接'"},
        {"q": "过去一年团队主动离职的同事大概几位，主要去了什么方向？",
         "warn": "HR 与主管给出的数字明显不一致"},
    ],
    "malicious_layoff": [
        {"q": "过去一年团队规模是扩大还是收缩？原因是什么？",
         "warn": "多次'组织架构调整'但说不出业务原因"},
        {"q": "公司近是否有过裁员或优化？补偿标准怎么执行？",
         "warn": "'没有'但招聘已冻结、脉脉有大量相关帖"},
        {"q": "岗位是新增还是补位？上一位离职原因是什么？",
         "warn": "同一岗位半年内换两人"},
    ],
    "risk_transfer": [
        {"q": "这个岗位是否需要个人垫资、押金、或对业务损失承担赔偿？",
         "warn": "要求签'损失承担'条款——《工资支付暂行规定》第16条限制扣款，"
                "《劳动合同法》第9条禁止收财物"},
        {"q": "劳动合同是和总公司、子公司还是第三方签？",
         "warn": "口头承诺 A 公司、合同签 B 公司或外包"},
        {"q": "是否要求注册个体户/合伙人、或以'培训贷'形式入职？",
         "warn": "一律视为高危，直接放弃"},
    ],
    "labor_arbitration": [
        {"q": "公司是否设有人力资源合规或员工关系岗？劳动争议一般怎么处理？",
         "warn": "'我们和员工都直接聊'——无流程时更容易走仲裁"},
    ],
    "hr_scheme_theft": [
        {"q": "如果安排笔试或提案作业，题目是通用题还是结合公司实际业务？成果版权归谁？",
         "warn": "题目就是他们正在做的需求，且无'不用于商业'声明"},
        {"q": "面试环节大约几轮？是否要求提交详细方案？",
         "warn": "要求可交付级方案却只有一轮非专业面试官"},
    ],
    "fake_recruitment": [
        {"q": "这个岗位是新增编制还是接替在职者？HC 批了吗？",
         "warn": "'长期招聘'但说不出编制"},
        {"q": "该岗位在招聘发布前挂了多少天？面试通过后多久发 offer？",
         "warn": "岗位挂半年不下线，常见于收集简历/做人才库"},
    ],
    "social_insurance_gap": [
        {"q": "五险一金从入职第几个月开始缴纳？基数按实际工资还是最低档？",
         "warn": "'转正后才交'违法（第58条要求30日内）；按最低档基数影响公积金与生育/失业待遇"},
        {"q": "试用期是否签合同、是否缴社保？",
         "warn": "试用不签合同——《劳动合同法》第19条禁止"},
    ],
    "contract_violation": [
        {"q": "试用期多长、薪资折扣多少？合同签几年？",
         "warn": "3 年合同配 6 个月以上试用期超限；试用期工资低于约定 80% 超限"},
        {"q": "是否要求签空白合同或放弃社保承诺书？",
         "warn": "一律高危"},
    ],
    "management_chaos": [
        {"q": "这个岗位向谁汇报？团队现在几个人，分工怎么切？",
         "warn": "面试官自己也说不清归属"},
        {"q": "近半年内部流程或负责人换过几次？",
         "warn": "频繁更换且无业务解释"},
    ],
    "business_risk": [
        {"q": "这条业务线今年的收入结构或主要客户是什么？盈亏状态如何？",
         "warn": "只讲愿景不讲现金流"},
        {"q": "公司最近一期融资/回款情况如何？是否有过欠付供应商款项？",
         "warn": "回避；结合执行信息公开网核查"},
    ],
    "discrimination": [
        {"q": "面试是否会问到婚育计划、户籍、星座等与岗位无关的问题？",
         "warn": "问了即违反《就业促进法》第31条，且预示晋升评价会带偏见"},
    ],
}

#: 无条件追加的通用问题：与检出结果无关，但能兜住漏判
UNIVERSAL: List[Dict[str, str]] = [
    {"q": "能否把薪资结构、发放日、试用期条款、社保基数写进 offer 邮件？",
     "warn": "只肯口头说明——一旦发生争议，举证责任虽在单位，你仍需先证明约定存在"},
    {"q": "如果入职三个月内我发现岗位描述和实际严重不符，是否可以按《劳动合同法》第38条解除并主张补偿？",
     "warn": "HR 表现出明显回避或反感"},
]

OFFER_STAGE: List[str] = [
    "拿到书面 offer 后，用国家企业信用信息公示系统核对工商注册名是否与合同主体一致。",
    "入职 30 日内确认缴费记录（社保 App / 个税 App 可查），未缴即刻留痕。",
    "保存 offer 邮件、招聘 JD 截图、面试沟通记录：JD 是'虚假招聘'与'岗位不符'的关键对照物。",
]


def generate(report: Union[VettingReport, Dict[str, Any]], limit: int = 12,
             include_universal: bool = True,
             include_offer_stage: bool = False) -> List[str]:
    """按风险严重度排序取问题，同维度只取前 2 条，避免清单过长没人真去问。"""
    rep = as_report(report)
    dims = [d for d in negative_dimensions(rep)
            if not d.get("insufficient_data") and float(d.get("score") or 0) > 0]
    veto_dims = {str(i.get("dimension") or "") for i in (rep.veto_items or [])}
    # 一票否决维度排最前：那里的答案最值得当场问清楚
    dims.sort(key=lambda d: (0 if d.get("code") in veto_dims else 1,
                             -float(d.get("score") or 0)))
    out: List[str] = []
    used_codes: set = set()
    for d in dims:
        code = str(d.get("code") or "")
        bank = QUESTION_BANK.get(code) or []
        name = d.get("name") or dimension_meta(code).get("name", code)
        for item in bank[:2]:
            line = f"【{name}】{item['q']}"
            if item.get("warn"):
                line += f" —— 危险信号：{item['warn']}"
            out.append(line)
        used_codes.add(code)
        if len(out) >= limit:
            break
    if include_universal and len(out) < limit:
        for item in UNIVERSAL:
            line = f"【通用】{item['q']}"
            if item.get("warn"):
                line += f" —— 危险信号：{item['warn']}"
            out.append(line)
    if include_offer_stage:
        out += [f"【入职前】{s}" for s in OFFER_STAGE]
    return out[:limit] if limit else out


def questions_by_dimension(code: str, limit: int = 3) -> List[str]:
    return [f"{i['q']} —— 危险信号：{i.get('warn', '')}".strip()
            for i in (QUESTION_BANK.get(code) or [])[:limit]]
