---
summary: 定义 CoCo M15（Beta 12，COCO-BETA-R52～R55）冻结规格：命名设计体系与空间原型参考目录、design_brief 与行为/工艺分层、真实渲染截图持久化与视觉复核门禁、视觉布局遥测及样例驱动提示重构。
read_when:
  - 设计、实现、复核或验收 M15（Beta 12）设计参考目录、design_brief、渲染截图持久化、review.record_visual 或视觉布局遥测
  - 核对 COCO-BETA-R52 至 COCO-BETA-R55 契约与防过拟合边界
---

# 优秀设计样例引导、真实截图视觉复核与工匠质量闭环（design-exemplars-and-visual-qa 维度）

本维度基于 2026-12-08 人类对 A/B #5（CoCo Beta 11 vs `managit`）的体验裁定（`managit` 在 UI 美术风格与易用性上胜出），以及 Claude Opus 5.5 视觉设计复盘 + Codex（`gpt-6.2-sol high`）架构取证联合归因（暴露四大通用结构短板：① 抽象 10 条 HCI 清单诱导 Agent 机械堆砌对应控件而非从优秀产品原型出发，且缺少命名设计体系与空间原型参考；② `t-oracle` 将布局微排版与行为契约混同冻结，束缚了前端负责人按真实渲染优化空间与动线；③ 托管 `ui_probe` 生成的真实双视口截图在临时目录清理时即销毁并被 `_probe_receipt` 剔除，导致 Leader 与重试 Worker 从未看见真实渲染画面，且 `candidate.freeze_local` 缺少视觉复核绑定；④ `audit.ergonomics` 缺少桌面首屏主按钮折线、移动视觉/DOM 倒序、并列分栏空洞、裁切滚动区与双冗余选择控件等关键视觉信号），定义 **M15 / Beta 12（`COCO-BETA-R52`～`R55`）** 冻结规格。所有改造严格保持 **100% 领域与技术栈无关**。

## COCO-BETA-R52 命名设计参考目录、`design_brief` 契约与行为/工艺分层

- **要求（`controller/design_references.py`、`controller/architect.py`、`controller/core.py`、`controller/context.py`、`controller/intent.py`）**：
  1. **版本化通用设计参考目录（`controller/design_references.py`）**：
     - 提供 `DESIGN_CATALOGUE_VERSION = 1`、`LAYOUT_ARCHETYPES`（8 种领域无关空间原型：`workbench`、`master_detail`、`data_table`、`conversational`、`canvas_inspector`、`wizard_flow`、`dashboard_grid`、`settings_form`）与 `DESIGN_REFERENCE_CATALOGUE`（每种原型映射空间平衡准则、命名设计体系/成熟产品参考如 Linear / Vercel / Stripe Dashboard / Notion / Figma / VS Code / Raycast / Airtable / ChatGPT / Apple HIG / Material 3 / GitHub Primer / Shopify Polaris / Refactoring UI / WCAG 2.2，以及应借鉴原则与应规避反模式）。
     - 提供只读渲染函数 `render_design_catalogue_summary()` 供提示词注入，保持精简且 100% 领域无关。
  2. **可选 `design_brief` 与 `design_decisions[].kind`（向后兼容）**：
     - 在 `coco-workpacks` v1、`oracle.register`、`oracle.draft`、`oracle.apply_decomposition` 新增可选顶层字段 `design_brief`（省略时完全兼容 M0–M14）：
       - `layout_archetype`：必填枚举，须属于 `LAYOUT_ARCHETYPES`；
       - `design_system_basis`：必填非空字符串（所采纳的设计体系或视觉规范基线）；
       - `exemplars`：必填非空数组（1～4 项），每项为 `{name, borrow, adapt_or_reject}` 三个非空字符串，明确写出参考来源、借鉴原则及针对当前任务的取舍；
       - `responsive_rule`：必填非空字符串（说明窄屏阅读/DOM 顺序与折叠策略）；
       - `anti_patterns`：必填非空字符串数组（1～8 条明确规避的反模式）；
       - `tokens`：可选对象（允许非空字符串键 `spacing_grid`、`type_scale`、`control_height`、`palette_roles`、`border_depth`、`radius_scale`）。
     - `design_decisions[]` 新增可选字段 `kind`（枚举 `"behavior" | "craft"`，省略时默认 `"behavior"`，100% 兼容 M14）：
       - 行为决策（`kind == "behavior"`）维持井盖原则强覆盖校验：每条 `id` 必须被 `verification_plan` 覆盖；
       - 工艺决策（`kind == "craft"`）须被 `verification_plan` 覆盖 **或** 处于已声明 `design_brief` 的视觉复核门禁覆盖范围内（仅当既无 `verification_plan` 覆盖又未提供 `design_brief` 时报 `INPUT_INVALID`）。
     - `oracle.apply_decomposition` 未显式传入 `design_brief` 时自动从 `coco-workpacks` 提取并持久化到冻结 Oracle；`controller/context.py` 将其注入 `inputs["oracle_design_brief"]`；`project.brief(include_details=True)` 透传 `design_brief`。
- **验收标准**：`controller/design_references.py` 导出完整 8 类原型与命名样例；非法 `layout_archetype`、空 `exemplars`、非法 `kind` 或无覆盖 `craft` 条目均报 `INPUT_INVALID`；合法 `design_brief` 经 `oracle.register` 与 `oracle.apply_decomposition` 持久化并注入 Worker `task.context`；历史无 `design_brief` 项目 100% 零回归。
- **来源**：2026-12-08 用户优秀设计参考要求与 Opus/Codex 联合分析；状态 `approved / complete`（M15 最终代码候选 `da99b4a`，待人类试用与 `verified`）。

## COCO-BETA-R53 真实截图安全持久化、`verification.screenshots`、视觉复核门禁与重试看图闭环

- **要求（`controller/local_verification.py`、`controller/core.py`、`controller/command_contracts.py`、`controller/context.py`、`controller/intent.py`、`mcp_facade.py`）**：
  1. **托管截图清洗与安全持久化**：
     - 在 `_run_ui_probe` 的临时目录清理前，无论审计 `PASSED` 还是 `FAILED`，均收集探针产出的有效 PNG 截图：校验为探针临时目录内的常规非符号链接文件、合法 PNG 文件头（`\x89PNG\r\n\x1a\n`）、大小 `<= 10 MiB`；剥离非关键 PNG 文本元数据块（`tEXt`/`iTXt`/`zTXt`），按内容 SHA-256 原子写入 `<COCO_HOME>/projects/<project_hash>/artifacts/ui-probe/<sha256>.png`（目录 `0700`、文件 `0600`）。
     - 验证回执 `ui_probe_result["artifacts"] = {"screenshots": [{"viewport": "<W>x<H>", "rel_path": "artifacts/ui-probe/<sha256>.png", "sha256": "<hex>", "bytes": <int>}, ...]}` 仅含相对路径与摘要，绝不向回执泄露宿主临时目录或 `COCO_HOME` 绝对路径，同时继续剥离裸 `screenshot_path`。
  2. **只读截图读取入口（`verification.screenshots` / `delivery_verification_screenshots`）**：
     - 新增只读命令 `verification.screenshots`（`scope_id`、可选 `verification_id`，默认取当前 run 最新含截图的验证，支持返回指定失败或通过验证），返回校验存在且匹配摘要的本地可读绝对路径 `screenshots: [{viewport, path, rel_path, sha256, bytes}]` 及 `ui_probe_summary`（`audit_passed`、`audit_issues`、`ergonomics_warnings`、`visual_telemetry`）。
  3. **绑定当前验证与组合树的视觉复核门禁（`review.record_visual` / `delivery_review_record_visual`）**：
     - 新增写命令 `review.record_visual`（`scope_id`、`request_id`、`verification_id`、`verdict: "PASS" | "NEEDS_POLISH"`、`summary`、可选 `findings` 非空字符串数组、可选 `reviewer_id`）：校验 `verification_id` 属于当前 run 且含已持久化 `ui_probe` 截图，将 `visual_review` 记录精确绑定至 `(verification_id, combined_tree, screenshot_digests)` 并落盘发事件 `review.visual_recorded`。
     - `candidate.freeze_local` 门禁强化：当项目冻结 Oracle 含 `design_brief` 且目标通过验证含持久化 `ui_probe` 截图时，强制要求存在绑定到**当前 `verification_id`、`combined_tree` 与 `screenshot_digests`** 且 `verdict == "PASS"` 的视觉复核记录——缺记录或最新为 `NEEDS_POLISH` 报 `CANDIDATE_PHASE_INCOMPLETE`；仅存在旧 `verification_id` / 旧 `combined_tree` 的视觉复核报 `EVIDENCE_STALE`。无 `design_brief` 或无 `ui_probe` 的历史项目保持 100% 兼容。
     - `project.brief` 透传 `visual_review_summary`，并在待视觉复核时给出 `RECORD_VISUAL_REVIEW` 推荐动作。
  4. **重试与本地重开看图上下文**：
     - `task.retry`（含失败重试与 `reopen_completed_local=True` 本地打磨重开）均保留触发前的 `retry_local_verification_id`（`reopen_completed_local` 在清除旧完成绑定前保留原通过验证 ID）；`controller/context.py` 在 `retry_context["ui_probe_feedback"]` 中注入该验证的 `audit_issues`、`ergonomics_warnings`、`visual_telemetry`、最新 `NEEDS_POLISH` 视觉评审 `findings` 与可读 `screenshots`（绝对路径+视口+摘要）。
- **验收标准**：`verification.local` 失败与通过均持久化剥离文本块后的真实 PNG 且回执不泄露 `COCO_HOME`；`verification.screenshots` 返回存在可读 PNG；含 `design_brief` 项目未做 `review.record_visual`、`NEEDS_POLISH` 或持旧 `verification_id` 视觉复核时 `candidate.freeze_local` 均被正确拦截，仅当针对最新通过验证记录 `PASS` 后放行；失败重试与 `reopen_completed_local` 均在 `task.context` 的 `retry_context.ui_probe_feedback` 中收到真实截图路径与视觉评审意见。
- **来源**：2026-12-08 Opus/Codex 真实渲染闭环建议；状态 `approved / complete`（M15 最终代码候选 `da99b4a`，待人类试用与 `verified`）。

## COCO-BETA-R54 客观视觉布局与控件工艺遥测（`controller/ui_probe.py`）

- **要求（`controller/ui_probe.py`）**：
  1. 在既有 `audit["ergonomics"]` 基础上保持全部现有门禁兼容，新增 ES5 兼容、零原始反斜杠的 6 项视觉布局信号与 `visual_telemetry` 摘要对象：
     - **`V2_VISUAL_DOM_ORDER`（归入 `--strict-ergonomics` 阻断）**：窄屏视口（`viewportWidth <= 640`）中检测到显式 CSS 视觉重排（`order != 0`、显式 `grid-row` 提前或 `flex-direction: column-reverse`），将不含表单控件的空结果/预览区视觉挪到主输入表单之前，违背 WCAG 1.3.2 / 2.4.3 阅读顺序。
     - **以下 5 项保持 `advisory`（写入 `signals`、`ergonomics_warnings` 与 `visual_telemetry` 供视觉复核与 UI 打磨，不因合理特例误杀正常页面）**：
       - `V1_CTA_BELOW_FOLD`：桌面视口（`>=1024px`）非吸顶主操作按钮底边超出首屏底边 `> 4px`（记录精确 `overflow_px`）；
       - `V3_COLUMN_IMBALANCE`：桌面视口（`>=1024px`）并列顶层双栏底边落差超过 `0.35 * viewportHeight` 且短栏下方形成明显空洞；
       - `V4_CRAMPED_SCROLL_CLIP`：可见 `<textarea>` 或带滚动裁切的 `<pre>`/`code`/预览容器显示行数 `< 1.8` 行且纵向溢出裁切内容；
       - `V5_REDUNDANT_CHOICE_AFFORDANCE`：带边框药丸/卡片 `<label>` 内同时渲染可见原生 radio/checkbox 圆框（双重交互指示），或同行内未定制 `<select>` 高度比相邻 `<input>` 矮 `> 6px`；
       - `V6_BORDER_NESTING`：可见带边框容器最大嵌套深度 `>= 4`。
  2. `audit["ergonomics"]["visual_telemetry"]` 结构化输出 `cta_fold_overflow_px`、`column_bottom_gap_px`、`max_border_nesting`、`distinct_font_sizes`、`mobile_visual_dom_inverted`。
- **验收标准**：移动端 `grid-row: 1` 将空结果区挪到表单前的夹具触发 `V2_VISUAL_DOM_ORDER` 且在 `--strict-ergonomics` 下阻断；桌面端超折线 CTA、左右分栏底边悬殊、42px 裁切 `pre`、药丸内嵌原生 radio 圆框与 4 层嵌套边框分别精准命中 `V1`/`V3`/`V4`/`V5`/`V6` 告警且不误阻断干净页面；干净工作台布局全绿；`_COLLECT_METRICS_JS` 通过 ES5 语法校验且含零原始反斜杠。
- **来源**：2026-12-08 Claude Opus 5.5 视觉盲区分析与 Codex 误报边界收敛；状态 `approved / complete`（M15 最终代码候选 `da99b4a`，待人类试用与 `verified`）。

## COCO-BETA-R55 样例驱动工匠提示、行为/工艺解耦与外层低重入规范

- **要求（`adapters/cli_harnesses.py`、`controller/architect.py`、`skills/SKILL.md`、`skills/roles/{leader,test,develop,integrate}.md`、`README.md`）**：
  1. **Prompt 重构（`_build_prompt` 与 `build_architect_prompt`）**：
     - 在 `Confirmed Baseline Requirements:` 与 `Reviewed Oracle:` 之间新增 `Oracle Design Brief:` 渲染段（若冻结 Oracle 含 `design_brief`），并在重试任务中新增 `Retry Visual Feedback:` 渲染段（透传持久化截图路径、视觉复核 `findings` 与 `audit_issues`/`ergonomics_warnings`）。
     - `t-oracle`（`quality` 模式）：注入精简版 `render_design_catalogue_summary()`，要求当基线含 UI 时先对照命名参考目录选定最契合的 `layout_archetype`、2–3 个命名参考样例（写明借鉴与舍弃）并产出 `design_brief`；**显式禁止 `t-oracle` 将易错的布局微排布（如空结果放侧栏、强制某控件外观）锁为刚性 `"behavior"` 测试契约**——只冻结行为结果、接口/数据契约、无障碍与可及性不变量，同时维持 M14 精简 1:1 表驱动测试剪枝。
     - UI `develop`（`quality` 模式）：以资深产品设计师+前端工程师视角全面兑现 `design_brief` 与参考样例的视觉工艺（平衡对齐、首屏折线内主按钮、自定义下拉/开关/分段控件、`<=2` 层边框、清晰平行项色相区分、等宽代码与比例正文、自然移动阅读序），并明确**禁止在沙箱内浪费调用反复试探本地回环 Playwright**——直接交付由 CoCo 托管真服务 `ui_probe.server` 产出双视口真实截图，并在重试轮直接依据 `Retry Visual Feedback` 精修。
  2. **技能手册与外层低开销纪律**：
     - 更新 `skills/SKILL.md`、`skills/roles/{leader,test,develop,integrate}.md` 与 `README.md`：固化 **「参考样例 → 行为/工艺分层 → 托管真服务截图 → Leader 强制看图与 `review.record_visual`（必要时 1 轮有界 `reopen_completed_local` 视觉打磨）→ 冻结候选」** 闭环；明确禁止外层 1 秒微等待轮询、禁止在 `wave.advance` 已托管出图后重复手工跑 `coco-ui-probe`、禁止为常规预检额外派生多余外层子代理。
     - 100% 保留 M6–M14 既有全部契约锚点与防过拟合纪律。
- **验收标准**：`_build_prompt` 完整渲染 `Oracle Design Brief:`、`Retry Visual Feedback:`、设计参考目录与行为/工艺解耦要求；`skills/*` 与 `README.md` 通过全量既有锚点测试与防过拟合审计，`managit check --root .` 0 错误。
- **来源**：2026-12-08 用户参考优秀设计与样例要求及双专家诊断；状态 `approved / complete`（M15 最终代码候选 `da99b4a`，待人类试用与 `verified`）。
