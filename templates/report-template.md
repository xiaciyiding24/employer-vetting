# 雇主背调报告 · 结构模板

> 用途：`SKILL.md` 与 `scripts/` 渲染器共用同一套章节顺序。
> 占位符用 `{key}` 形式，由 `scripts/utils.py` 的 `render_template()` 填充；
> 缺失的键留空而不是编造内容。

# 雇主背调报告 · {company}

- **调查对象**：{company}
- **用工身份**：{unit_type}
- **城市 / 行业**：{city} / {industry}
- **调查时间**：{date}
- **风险分级**：{grade}

## 一、结论

{verdict}

## 二、单位类型与口径

{unit_profile}

## 三、风险维度

{risk_dimensions}

## 四、正面信号

{positive_dimensions}

## 五、专项深挖

{overtime}
{salary}
{recruitment}
{reviews}
{timeline}

## 六、横向与纵向对比

{comparison}

## 七、人工核查清单

{checklist}

## 八、面谈反问清单

{interview_questions}

## 九、证据附录

{evidence_appendix}

## 十、涉及法条

{legal_basis}

## 十一、维权渠道

{remedy_channels}

## 十二、口径与免责声明

{disclaimers}
