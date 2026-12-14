# 变更记录

## [1.5.1] - 2026-12-09

### 修复

- 上传解析失败「该名称已被使用」：展示名「雇主背调 · 求职避雷调查官」与专家包
  `employer-vetting` 重名，平台要求同类型资产展示名唯一。技能包展示名改为
  「Offer 尽调 · 求职避雷调查官」，英文名同步改为
  `Offer Due Diligence — Job Seeker Risk Investigator`；
  技能标识 `name` 保持 `employer-vetting` 不变（同名专家包属于不同资产类型）。

## [1.5.0] - 2026-12-09

### 升级（按 WorkBuddy 技能包官方规范 docs/skill 的子资源目录）

- 补齐官方三类子资源目录：`references/`（参考资料）、`scripts/`（可执行脚本）、
  `templates/`（模板文件），并新增 `templates/report-template.md` 与
  `templates/checklist-template.md`，供报告与核查清单复用同一套章节结构。
- 引擎模块按官方「scripts/ 存放可执行脚本」约定扁平化：`core/`、`sources/`、`analysis/`、
  `output/`、`workflows/` 五个子包合并进 `scripts/`，原 `__init__.py` 的公开 API
  由 `scripts/analysis.py`、`scripts/output.py`、`scripts/workflows.py` 三个聚合层承接，
  对外调用方式与工具清单不变。
- 导入语句由包限定（`from core.utils import ...`）改为扁平绝对导入
  （`from utils import ...`），`sys.path` 以 `scripts/` 为根；`config.json`、
  `run_tests.py`、`clean.py`、`mcp_server.py` 同步移入 `scripts/`。
- `SKILL.md` 补齐 `templates/` 引用与官方子资源说明；README 结构图与运行命令同步更新。

### 测试

- 新增官方结构守卫：`references/` / `scripts/` / `templates/` 三目录齐全、frontmatter
  必填字段、子资源被正文引用、目录深度不超过两级、零二进制；版本链与工具数对账同步更新。

## [1.4.0] - 2026-12-09

### 升级（按 WorkBuddy 技能包官方规范 docs/skill）

- 目录结构按平台解析限制调整为两级：根目录放 `SKILL.md`、`mcp_server.py` 等脚本与
  `README.md` / `CHANGELOG.md`；二级目录为 `core/`、`sources/`、`analysis/`、`output/`、
  `workflows/`、`tests/` 与 `references/`，所有文件不超过「根目录/二级目录/文件」。
  新增 `@references/knowledge-base.md` 导航。
- `SKILL.md` frontmatter 补齐官方必填/展示字段：`author`、`examples_zh`（3 条）、
  `examples_en`（3 条），保留 `display_name` / `display_name_en` / `description_zh` /
  `description_en` / `version`；正文所有路径改为根目录与 `references/` 口径。
- 运行期数据默认写系统临时目录，不再写回技能包；移除旧版必须随包附带
  `data/mcp_sources.json` 的做法，注册表改为环境变量注册 + 运行期生成。
- 移除专家包专用文件（`.codebuddy-plugin/`、`agents/`、头像、旧 `build_expert_package.py`）；
  新增 `build_skill_package.py`，校验 frontmatter 字段、版本链、工具数、目录结构与二进制白名单，
  产物为单顶层目录的技能 zip。

### 测试

- 新增技能包结构守卫：根目录文件、二级模块目录、`references/`、目录深度不超过两级、
  frontmatter 必填字段与零二进制检查；工具数对账与版本链扩展至 README / CHANGELOG。

### 修复

- 上传解析失败「目录层级超限」：原 `scripts/core/`、`references/data/` 形成三级目录；
  现已全部压平到两级，并加入构建期深度守卫防止回归。

## [1.3.1] - 2026-11-17

### 修复

- 市场审核判「内置文件缺失」：SKILL.md / README / config.json 引用的
  `data/mcp_sources.json` 不在包内。该文件是第①层外部 MCP 桥的注册表，
  运行期缺失会自动降级，但审核按文件字面路径核对。现在随包附带空模板
  （`sources: []`），构建时无条件重置为空注册表——本机注册过的源
  （可能含私有命令）不会跟着发布包走。
- 构建闸新增两项守卫：包内必须存在 `data/mcp_sources.json` 且 `sources` 为空；
  文档里引用的 `data/*.json` 路径必须真实存在。测试数 281 → 283。

## [1.3.0] - 2026-11-17

### 变更

- 对齐 WorkBuddy 技能市场文档（open.workbuddy.cn/docs/skill）：SKILL.md frontmatter 补齐必填
  `author`，新增 `examples_zh` / `examples_en` 各 3 条；`description` 收敛为一句话并保留
  「背调/避雷/offer/加班/裁员」触发词，`description_zh` / `description_en` 精简为详情页介绍。
  长能力说明留在正文，frontmatter 由 3837 bytes 降到 1616 bytes。
- 明确核心交付物为**分级报告**：对话框先给摘要，按需导出 Markdown / HTML（证据明细可出 CSV），
  导出目录走 `EMPLOYER_VETTING_EXPORT_DIR`，不写进技能包。
- 构建闸新增技能入口校验：frontmatter 必填字段、示例条数、description 长度与 6144 bytes
  体积边际；技能包继续零二进制、无 `.codebuddy-plugin`、无头像。
- 新增两项技能入口守卫测试，测试数 279 → 281。

## [1.2.0] - 2026-11-11

### 修复

- 专家市场解析失败：补上必填的 `avatars/expert.png`（512×512、≤500KB）。头像源文件外置在
  `../_assets/expert.png`，构建专家包时注入；源目录继续零二进制，技能包不带图片。
- `quickPrompts` 由 4 条收敛为 3 条，`displayDescription.zh` 由 80 字压缩到 48 字，
  满足专家市场「各 3 条 / 40–50 字」的硬性要求。
- 修正 SKILL.md 里与 v1.1.1 代码相反的粘贴分派说明：短名同时命中多家时进歧义桶、
  不归任何一家；只有完全分不出来时才归第一家并在 notes 提示。
- 文档中的测试数 264 更正为实际 279（含本轮新增的清单、头像与版本链守卫）。

### 增强

- 构建闸补齐专家市场字段校验：tags 与 quickPrompts 各 3 条、`defaultInitPrompt`
  必须等于 `quickPrompts[0]`、`displayDescription.zh` 40–50 字、avatar 路径与
  512×512/≤500KB、六处版本链、CHANGELOG 最新版本、工具数与 `metadata.mcp_tools` 对账。
- 新增 CHANGELOG.md 并纳入专家包。
- 新增清单字段、头像尺寸与版本链守卫测试；技能包仍保持零二进制、无 `.codebuddy-plugin`。

## [1.1.1] - 2026-10-09

### 修复

- 粘贴文本分派：全名 → 宽松键 → 去城市前缀短名三级匹配；短名同时命中多家时进
  `_ambiguous` 桶并转 warning，不再把「人民医院 夜班费拖欠」静默记到第一家头上。
- 等级标签：grade 为「不评级」/「N/A」时不再拼「级」字，避免整类扫描报告读成
  「不评级 级」。
- 长粘贴截断：单段无空行的超长文本硬切；六个分析模块统一使用 `core.utils.evidence_text`，
  正文优先、重复片段去重，长帖尾部的「无偿加班」不会再被重复内容吃掉预算。
