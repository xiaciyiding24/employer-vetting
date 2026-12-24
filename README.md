# Offer 尽调 · 求职避雷调查官（Employer Vetting）

<a id="top"></a>

![封面：Offer 尽调 · 求职避雷调查官 — Employer Vetting](assets/cover.png)

> **中文** · Offer 尽调：13 项风险维度 × 17 类用人单位，三层降级取证，每条结论都带出处与置信度，证据不足就直说
>
> **English** · Offer due diligence: 13 risk dimensions across 17 employer types, three-tier evidence fallback, every finding with source and confidence — or an honest not enough evidence

**Start here / 从这里开始** · [⚡ Quickstart / 30 秒上手](#quickstart) · [English](#english) · [Download ZIP / 下载](https://github.com/xiaciyiding24/employer-vetting/releases/latest/download/employer-vetting.zip) · [All 29 Skills / 全部合集](https://github.com/xiaciyiding24/xiaciyiding24)

**中文** · [⚡ 30 秒上手](#quickstart) · [English ↓](#english) · [下载 ZIP](https://github.com/xiaciyiding24/employer-vetting/releases/latest/download/employer-vetting.zip)

<a id="quickstart"></a>
## ⚡ 30 秒上手 · 30-second quickstart

**让 Agent 自己装（推荐）**：把仓库链接发给支持 `SKILL.md` 的 Agent（Claude Code / Codex / WorkBuddy 等），然后直接说：

> 读一下 https://github.com/xiaciyiding24/employer-vetting，安装 Employer Vetting 技能，然后帮我背调「某某科技有限公司」：有人反馈「22 点才下班，加班费一分钱没有」。

**Install with your agent** — send the repo URL to a `SKILL.md`-compatible agent and say:

> Read https://github.com/xiaciyiding24/employer-vetting, install the Employer Vetting skill, then vet 某某科技有限公司. Employees report leaving at 22:00 with no overtime pay.

[![Download ZIP](https://img.shields.io/badge/Download_ZIP-2ea44f?style=for-the-badge&logo=github&logoColor=white)](https://github.com/xiaciyiding24/employer-vetting/releases/latest/download/employer-vetting.zip) [![All_29_Skills](https://img.shields.io/badge/All_29_Skills-0969da?style=for-the-badge&logo=github&logoColor=white)](https://github.com/xiaciyiding24/xiaciyiding24)

⭐ [喜欢就点个 Star / Star this repo](https://github.com/xiaciyiding24/employer-vetting/stargazers) — 你的 Star 会帮助更多人发现这个 Skill。/ Your star helps more people discover it.

**手动安装**：下载仓库或 Release ZIP 后，在仓库根目录执行：

```bash
# 一条命令安装（推荐，自动识别 SKILL.md）/ one-command install via skills CLI
npx skills@latest add xiaciyiding24/employer-vetting
# 或者 / or clone the repo
git clone https://github.com/xiaciyiding24/employer-vetting.git
cd employer-vetting
python -m pip install -r scripts/requirements.txt   # 可选：requests（第②层直连）与 pytest（测试）
cd scripts
python -c "from pipeline import run; print(run('帮我背调某某科技有限公司', layers=('manual',), pasted_texts=['22 点才下班，加班费一分钱没有'], formats=['dialog'])['dialog'])"
python mcp_server.py --selftest
```

**环境 / Requires**：Python 3.9+。规则引擎、评分、报告与 MCP Server 只用标准库，核心可离线运行；第②层直连抓取需可选 `requests>=2.28`（缺失自动跳过），`pytest` 仅用于测试。`python -m pip install -r scripts/requirements.txt` 会安装两者。无需 API Key；外部 MCP 源如需凭证，只走环境变量。

**完整说明 / Docs ↓** [English](#english) · [回到顶部 / Top ↑](#top)

---

当前版本：**1.5.1** · 更新于 2026-12-09 · 作者 Skill of Me · [SKILL.md](SKILL.md) · [更新日志](CHANGELOG.md)

**Offer 尽调 · 求职避雷调查官**（英文显示名 **Offer Due Diligence — Job Seeker Risk Investigator**）是一款面向校招与社招求职者的雇主背调技能：在接 offer 前，把公开渠道与用户提供的材料整理成可核对的风险证据，帮你决定「还要问什么、查什么」，而不是替你拍板。

## 它解决什么问题

| 你现在的处境 | 它会给你什么 |
| --- | --- |
| 拿到一个 offer，想知道有没有坑 | `single_company`：13 项负面风险逐项评估、5 项正面信号、单位类型口径、人工核查清单与面谈反问。 |
| 手里不止一个机会 | `multi_compare`：按维度对齐的横向对比、显著差异、各家时间线与「本批最差口径」。 |
| 想了解某地或某行业的整体情况 | `region_industry`：仅作**线索层**，综合分强制为 0，不发「黑榜」排名；交付该地区 / 行业应优先核查的方向与渠道。 |
| 只听到一句爆料 | 把原话贴进 `pasted_texts`，离线规则会复算命中维度、置信度，并列出被否定或豁免的片段。 |
| 想专门核实一个点 | 五个专项（工时加班、薪酬核验、招聘真实性、口碑主题、人员流动）加一条纵向时间线。 |

> **「没查到」不等于「没有问题」。** 被登录墙、反爬挡住的渠道，以及样本不足的结论，会原样出现在报告中；缺证据就不下结论。

## 何时使用

**适合**：接 offer 或面试前做雇主风险初筛；在多个机会之间做对比；对加班、欠薪、职场 PUA、恶意裁员、虚假招聘、社保、试用期合规或仲裁记录有具体担忧；想让 Agent 直接给出可执行的核查清单和面谈问题。

**不适合**：替律师收集维权证据、对具体个人做背景调查、投资或商业尽职调查，或需要法律意见与「保过」式承诺的场合。输出只是风险信号分级，不是对公司的最终裁决。

## 能力一览

| 模块 | 内容 |
| --- | --- |
| 三种分析范围 | `single_company` 单一雇主、`multi_compare` 多家横向对比、`region_industry` 地区 × 行业线索扫描（综合分强制 0）。 |
| 三层数据采集 | 外部 MCP 桥 → 内置公开网页直连抓取 → 人工核查清单与用户回填；每层自动降级。 |
| 风险与正面信号 | 13 项负面风险 + 5 项正面信号；带否定窗口、疑问句检查和正面抵冲，降低误读。 |
| 证据与评分 | 每条证据带来源、原文与置信度；0–100 综合风险分映射 A–E 五级；一票否决规则直接判 E。 |
| 单位类型口径 | 17 类主体，外加编制、备案制、合同制、劳务派遣、外包、规培 / 实习等身份；只改变解读与核查路径，不改分数。 |
| 专项与时间线 | 工时加班、薪酬核验、招聘真实性、口碑主题、人员流动，以及纵向证据时间线。 |
| 交付 | 对话框分级摘要；Markdown / HTML / CSV；人工核查清单、面谈反问清单、证据附录、相关法条与维权渠道。 |

### 13 项负面风险

恶意压低薪水 / 拖欠工资、996 / 007 / 强制无偿加班、欺压员工 / 职场 PUA / 人格侮辱、恶意裁员 / 变相逼退、要求员工承担无限风险、劳动仲裁 / 涉诉高发、HR 套取面试者方案、虚假招聘、社保公积金不缴少缴、劳动合同 / 试用期违规、管理混乱 / 组织内耗、经营与合规风险、就业歧视。

### 5 项正面信号

薪酬福利良好、工时友好 / WLB、团队氛围与文化、成长发展空间、经营与雇佣稳定性。

### 如何评分

每条命中都附来源与置信度。命中强度分三档：strong 0.9、medium 0.65、weak 0.35；句式规则命中的基础置信度为 0.775。规则带 6 字否定窗口：「不加班」「不收押金」这类句子会被识别为否定；疑问句不会当作陈述；正面表述还可通过 `positive_counters` 抵冲。

维度分按 `100 × (1 − exp(−0.55 × Σ置信度加权命中))` 计算，总分按维度权重聚合（critical 权重 ×1.2，最多取权重最高的 12 个维度计分），映射到 A–E：0–19 A、20–39 B、40–59 C、60–74 D、75–100 E。命中一票否决规则的维度直接判 E；触发规则涉及欠薪、风险转嫁、经营合规、虚假招聘、劳动仲裁高发、就业歧视等，共 9 条。置信度低于 0.30 的命中只展示、不计分。

## 三层采集与 36 个渠道

| 层 | 来源 | 行为 |
| --- | --- | --- |
| ① `mcp` | 外部 MCP 桥 | 通过 `mcp_sources` 或环境变量登记招聘、点评、社媒、工商司法等 MCP 源，并按工具名关键词路由。未配置时自动跳过。 |
| ② `fetch` | 内置直连 | 抓取公开页面并按规则解析，需要可选 `requests`；未安装时自动跳过。 |
| ③ `manual` | 人工核查清单 | 生成可直接点开的检索式与深链，标明「看什么、为什么看」；把原文、评论或链接贴回 `pasted_texts` 后可离线复算。 |

渠道共 **36 个**：招聘平台 9、自媒体 7、论坛 7、权威公示源 8、搜索引擎 5（清单见 `references/platforms.json`）。

每个渠道的 `blocked` / `unavailable` 状态会原样出现在报告里；搜索没有结果不等于「干净」。直连抓取请求随机间隔 2–6 秒、20 秒超时、最多重试 2 次（退避 1.8×），遇到反爬或登录墙即停，不绕过验证码、不登录抓取、不收集个人隐私。外部 MCP 源若需凭证，只通过环境变量传入。

## 17 类单位口径

17 类主体（含 `unknown`）：央企及子公司、地方国企、党政机关 / 公务员、事业单位、医院、学校、工厂、建筑施工、平台灵活用工、创业工作室、私营企业、小微企业、外企、合资企业、金融机构、社会组织。另有编制、备案制、合同制、劳务派遣、外包、规培 / 实习等用工身份。

单位类型只影响解读重点与核查渠道（`unit_note`），**不改分数**；类型置信度低于 0.45 时标为「待确认」。匿名爆料不会因为贴了一个「大厂」标签就更可信。

## 五个专项与时间线

| 专项 | 做什么 | 数据不足时 |
| --- | --- | --- |
| 工时加班 | 识别 996 / 007、大小周、强制或隐形加班，并结合每日工时与加班费基数推算。 | 缺每日工时或加班费基数时，不推算、不给金额。 |
| 薪酬核验 | 拆解 offer 的固定 / 浮动薪酬与试用期条款，对照市场基准、当地最低工资及常见合同红旗。 | 有效样本少于 5 条时不给薪资区间；最低工资为快照，始终标记需复核。 |
| 招聘真实性 | 查长期挂网、岗位与描述不符、收费、押证件、招转培、借考核套方案等信号。 | 「未检出」不代表岗位真实。 |
| 口碑主题 | 按 HR、直属领导、同事、考核与目标、待遇等主题归类，对比在职 / 离职 / 面试者视角。 | 有效评论少于 3 条时只列原文，不给统计结论。 |
| 人员流动 | 看裁员批次、劳动仲裁密度、招聘规模与参保人数之间的背离。 | 缺数据就不算缺口。 |

另有 `timeline_evidence`：按 0–6 个月、6–12 个月、1–2 年、2–3 年、3 年以上分桶，观察风险信号是近期集中出现还是长期累积。没有证据的时间桶不会被补内容。

## 输出

`pipeline.run()` 默认输出对话框可读的分级摘要；`formats` 可加 `markdown`、`html`、`csv`。报告通常按下面的结构组织：

1. **结论摘要** — 等级、风险分、主要信号与数据缺口
2. **单位类型与口径** — 主体类型、用工身份、置信与待确认项
3. **13 项风险维度与无信号维度** — 逐项列出；未检出就写「无信号」
4. **正面信号** — 5 项正面表述与证据
5. **五个专项与时间线**
6. **横向比较矩阵** — 多家比较时按维度对齐
7. **人工核查清单** — 可点开的检索式、深链，以及「看什么、为什么看」
8. **面谈反问清单** — 针对命中维度的具体问题
9. **证据附录** — 来源、原文摘录、置信度与时间
10. **涉及法条** — 仅引用 `references/legal_reference.json` 中已核对的条目
11. **维权渠道** — 12333、劳动监察、劳动仲裁委、法律援助等
12. **口径与免责声明**

每条发现都回答三个问题：**看到了什么、来自哪里、有多可信**。没有信号的维度明确标注，不写成「没有问题」。导出文件写入 `EMPLOYER_VETTING_EXPORT_DIR`（未设置时为系统临时目录）。

## 更多用法

以下命令均在 `scripts/` 目录执行，使用 `manual` 层离线复算。

**导出 Markdown + HTML**：

```bash
python -c "from pipeline import run; r=run('帮我背调某某科技有限公司', layers=('manual',), pasted_texts=['22 点才下班，加班费一分钱没有'], formats=['dialog','markdown','html']); print(r['dialog']); print(r['outputs']['files'])"
```

**多家对比**：

```bash
python -c "from pipeline import run; print(run('对比甲公司和乙公司', companies=['甲公司','乙公司'], layers=('manual',), pasted_texts=['甲公司长期强制加班；乙公司试用期不签合同'], formats=['dialog'])['dialog'])"
```

**MCP Server**：在 `scripts/` 执行 `python mcp_server.py`，或在仓库根执行 `python scripts/mcp_server.py`。`--selftest` 会离线检查 25 个工具的注册与关键路径。协议是行分隔 JSON-RPC 2.0，stdout 只走协议帧，诊断日志走 stderr。

## MCP 工具（25 个）

| 类别 | 工具 |
| --- | --- |
| 全流程与呈现 | `run_vetting`、`quick_verdict`、`render_report`、`dialog` |
| 采集与来源 | `collect_evidence`、`build_checklist`、`mcp_sources` |
| 规则与评分 | `scan_text`、`score_evidence` |
| 五个专项 | `analyze_overtime`、`analyze_salary`、`analyze_recruitment`、`analyze_reviews`、`analyze_turnover` |
| 对比与时间线 | `compare_evidence`、`timeline_evidence` |
| 知识层 | `list_dimensions`、`list_platforms`、`legal_reference`、`minimum_wage` |
| 单位类型 | `unit_types`、`unit_playbook`、`identify_unit_type` |
| 台账与自检 | `evidence_ledger`、`health_check` |

## 配置与数据边界

- 只读知识库在 `references/`（风险分类、平台表、法条、薪酬基准、单位类型、知识库导航）；运行期台账、缓存与导出默认写入系统临时目录，不写回技能包。
- `EMPLOYER_VETTING_DATA_DIR` 与 `EMPLOYER_VETTING_EXPORT_DIR` 可重定向运行期数据与导出目录。
- 外部 MCP 源可用工具 `mcp_sources` 管理，或用 `EMPLOYER_VETTING_MCP_COMMAND`、`EMPLOYER_VETTING_MCP_NAME`、`EMPLOYER_VETTING_MCP_ENV_*`、`EMPLOYER_VETTING_MCP_CATEGORIES` 登记。密钥只走环境变量，不写入配置文件；没有配置 MCP 源时这一层会被跳过。
- 网络请求保持克制：随机 2–6 秒间隔、20 秒超时、2 次重试、1.8× 退避；被反爬或登录墙挡住就停并记 `blocked`，不绕过访问控制。
- 反编造约束：不编造金额、日期、案号、法条号、参保人数或薪资分位；报告只陈述材料支持的事实并注明出处。收入、样本量和时效不足时，不把推断写成结论。

## 边界与免责

- **是风险信号，不是裁决**：A 级不等于「好公司」，E 级对应的是已命中的严重信号；本技能不做道德背书。
- **「没查到」不等于「没有问题」**：`blocked`、`unavailable` 和样本不足会在报告里呈现，不能用「低风险」当作安全担保。
- **数据有局限**：公开渠道与用户材料可能过期、片面或错误；重要决定请用官方公示、劳动合同原文和在职 / 前员工面谈交叉核对。
- **不是法律意见**：涉及劳动仲裁时效等硬期限、劳动关系认定或维权取证，请咨询 12333、当地劳动监察、劳动仲裁委或律师。
- **访问与隐私边界**：不冒充身份、不绕过登录或验证码、不抓取非公开个人数据、不代你发布任何内容。

## 仓库结构

```text
employer-vetting/
├── SKILL.md                  # 技能入口与元数据
├── README.md / CHANGELOG.md
├── references/               # 只读知识库：风险分类、平台表、法条、薪酬基准、单位类型
├── scripts/                  # 规则引擎、抓取、评分、报告与 MCP Server
├── templates/                # 报告与核查清单模板
├── tests/                    # 离线回归测试与技能包规范守卫
└── build_skill_package.py    # 构建与校验
```

## 测试与打包

```bash
cd scripts
python run_tests.py         # 离线回归测试与规范守卫（需要 pytest）
python clean.py --check     # 检查运行期产物与包卫生
cd ..
python build_skill_package.py           # 构建发布 zip
python build_skill_package.py --verify  # 只校验已有 zip
```

发布 zip 顶层为单一 `employer-vetting/` 目录，包含 `SKILL.md`、`references/`、`scripts/`、`templates/` 与 `tests/`；构建前会校验 frontmatter、目录结构、版本链与 25 个工具的对账，构建后重开 zip 终检。

---

<a id="english"></a>
## English

**Offer Due Diligence — Job Seeker Risk Investigator** is an evidence-graded employer background-check skill for job seekers. Before you accept an offer, it turns public sources and materials you supply into a traceable risk picture: what was found, how strong the evidence is, what is missing and what to ask next. It runs in a `SKILL.md`-compatible agent or as a stdio MCP server, and never turns missing data into a clean verdict.

### Who it is for

This skill is for campus and experienced candidates who want a second opinion before signing an offer; for anyone comparing two or more opportunities on overtime, pay, hiring authenticity, reviews or turnover; and for agents that need a structured due-diligence workflow. It is not a legal case-building tool, commercial due-diligence product or individual background check, nor a substitute for a lawyer or official registry.

### What it does

- **Three scopes.** A single-company review, a region × industry scan (a lead-generation checklist only, with the composite score forced to 0), or a multi-company comparison with a timeline.
- **13 negative risk dimensions and 5 positive signals.** Risks include wage suppression and arrears, 996/007 and forced unpaid overtime, abuse and workplace PUA, malicious layoffs, risk transfer, high arbitration or litigation volume, HR taking candidates' work, fake recruitment, social-insurance gaps, contract or probation violations, management chaos, business or compliance risk and discrimination. Positive signals cover pay and benefits, work–life balance, team culture, growth and employment stability.
- **Three data layers.** External MCP bridge first, then built-in fetchers for public pages, then a manual checklist of search queries and clickable deep links. Direct fetching needs the optional `requests` package; the checklist always works offline. The catalogs cover 36 channels: 9 recruitment platforms, 7 social-media sources, 7 forums, 8 authoritative sources and 5 search engines.
- **Evidence first.** Every claim carries a source and a confidence value. Strong, medium and weak mentions start at 0.9, 0.65 and 0.35; negation windows and question detection stop "we do not work overtime" from becoming a hit. A dimension scores `100 × (1 − exp(−0.55 × confidence-weighted hits))`; weighted dimensions roll up into grades A–E. Certain triggers — including wage arrears, risk transfer, business or compliance risk, fake recruitment, arbitration clusters and discrimination — force grade E. Hits below 0.30 confidence are shown but not scored.
- **Context that does not distort the score.** 17 employer types (SOEs, public institutions, hospitals, schools, factories, construction, platform work, startups, private firms, foreign and joint ventures, financial institutions, social organizations and unknown) plus employment arrangements (establishment, filing-based, contract, dispatch, outsourcing) add interpretation only; they never change a score.
- **Special analyses and deliverables.** Five analyses cover overtime, pay, recruitment authenticity, review themes and turnover, plus a time-bucketed evidence timeline. Outputs include a dialog summary and Markdown, HTML or CSV reports, positive signals, an interview question checklist, a source-linked evidence appendix, verified legal references and a remedies/channels section.

### Quick start

Requires Python 3.9+. The rule engine, scoring, reports and MCP server use the standard library only; direct fetching uses optional `requests>=2.28`, and tests use `pytest`. Install optional extras with `python -m pip install -r scripts/requirements.txt`.

```bash
git clone https://github.com/xiaciyiding24/employer-vetting.git
cd employer-vetting
python -m pip install -r scripts/requirements.txt
cd scripts
python -c "from pipeline import run; print(run('帮我背调某某科技有限公司', layers=('manual',), pasted_texts=['22 点才下班，加班费一分钱没有'], formats=['dialog'])['dialog'])"
python mcp_server.py --selftest
python mcp_server.py
```

The `pipeline.run()` example runs offline from pasted text. For an MCP client, start `python scripts/mcp_server.py` from the repository root. It speaks newline-delimited JSON-RPC 2.0 over stdio and exposes 25 MCP tools for full vetting, evidence collection, scoring, five special analyses, comparison, unit-type guidance and self-checks.

### Configuration and data boundaries

- Runtime ledgers, caches and exports go to the system temp directory by default; set `EMPLOYER_VETTING_DATA_DIR` and `EMPLOYER_VETTING_EXPORT_DIR` to redirect them. Read-only reference data lives in `references/` and is never written back.
- Register external MCP sources through `mcp_sources` or with `EMPLOYER_VETTING_MCP_COMMAND`, `EMPLOYER_VETTING_MCP_NAME`, `EMPLOYER_VETTING_MCP_ENV_*` and `EMPLOYER_VETTING_MCP_CATEGORIES`. Credentials are passed only through environment variables, never stored in config files. If no MCP source is configured, that layer is skipped.
- Direct fetching is polite: random 2–6 second gaps, a 20-second timeout and two retries with 1.8× backoff. If a site blocks the request, it stops and reports `blocked`; it does not bypass login or anti-bot checks. A blocked source is not an empty result.
- The anti-fabrication rule is strict: do not invent amounts, dates, case IDs, laws, insured headcount or salary percentiles. Legal citations come only from checked entries in `references/legal_reference.json`. Evidence gaps stay visible in the report.

### Limitations

- A report is a risk-signal grade, not a verdict on whether a company is "good", not a legal opinion and not a guarantee. Absence of a hit means no matching evidence was found; it does not prove the absence of a problem.
- Public and user-supplied data can be incomplete, outdated or wrong. A salary range needs at least five valid samples; a minimum-wage snapshot is always flagged for verification; fewer than three reviews triggers a sample warning; missing daily hours or an overtime base means no overtime calculation.
- Direct fetching depends on optional `requests` and on sites allowing access; some sources will be blocked or require manual work. Check findings against official registries, the contract itself and people who have worked there.
- This is desk research: it does not conduct interviews, verify identities, search private records or monitor sources.

---



## 使用边界 / Usage boundaries

- **中文**：请先阅读 `SKILL.md` 与仓库内的 `references/`；核验输入、来源、假设与输出，再用于实际决策。涉及外部发送、提交、付款、投资或隐私数据时，最终操作由用户确认。
- **English**: Read `SKILL.md` and the repository references first. Verify inputs, sources, assumptions and outputs before acting. For external messages, submissions, payments, investments or private data, the user should make the final decision.

## License / 许可

MIT License © 2026 xiaciyiding24 · 可自由使用、复制、修改、合并、发布、分发、再许可及销售，须保留版权与许可声明。见 [LICENSE](LICENSE)。

<p align="right"><sub><a href="#top">↑ 中文 / Back to top</a></sub></p>
