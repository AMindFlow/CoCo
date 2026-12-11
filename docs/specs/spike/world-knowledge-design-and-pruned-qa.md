---
summary: 定义 CoCo M14（Beta 11，COCO-BETA-R48～R51）冻结规格：交付模式（quality 默认/prototype）、井盖原则设计条目与测试追溯、世界知识 HCI 提示与反过度测试剪枝、托管真服务 ui_probe 与人体工学审计及 LPT 关键路径优化。
read_when:
  - 设计、实现、复核或验收 M14（Beta 11）交付模式、世界知识设计条目、测试剪枝、托管服务 UI 探针与关键路径调度
  - 核对 delivery_mode、design_decisions、verification_plan、ui_probe.server、audit.ergonomics 或 wave.advance timings 契约
---

# 世界知识主动设计、精准测试剪枝与真服务 UI 门禁（world-knowledge-design-and-pruned-qa 维度）

本维度基于 2026-12-08 人类对 A/B #3（对账单）与 A/B #4（提示词角斗场）的真实体验反馈，以及 Orchestrator + Codex（`gpt-6.2-sol high`）+ Claude Opus 5.5 联合根因分析（发现四大通用结构缺口：① `codex_exec` 提示词缺少角色工匠与人机交互世界知识引导，导致 `t-oracle` 冻结出缺默认示例、布局反直觉且偏重防御性微契约的蓝图；② `verification.local.ui_probe` 仅接受静态 `html` 迫使前端放弃正常服务端运行形态，且 `--audit` 缺少往返滚屏、空白无引导表单、焦点按钮与桌面触控尺寸等 HCI 信号；③ 缺少默认高质量 `quality` 与快速原型 `prototype` 双模式及“井盖原则”设计条目-测试追溯机制；④ 缺乏反 GPT-6 过度防御/冗余测试剪枝纪律，且关键路径调度未优先派发高耗时重任务），定义 **M14 / Beta 11（`COCO-BETA-R48`～`R51`）** 冻结规格。所有改造严格保持 **100% 领域与技术栈无关**。

## COCO-BETA-R48 交付模式（`quality` 默认 / `prototype`）与“井盖原则”设计条目-测试追溯

- **要求（`controller/command_contracts.py`、`controller/core.py`、`controller/context.py`、`controller/architect.py`、`controller/intent.py`）**：
  1. **双交付模式（`delivery_mode`）**：
     - `project.register` 的可选 `policy.delivery_mode` 与 `baseline.confirm` 的可选顶层字段 `delivery_mode` 均接受枚举 `"quality"` 或 `"prototype"`（非法类型或枚举值报 `INPUT_INVALID`，字段路径分别为 `/policy/delivery_mode` 或 `/delivery_mode`）。
     - 生效优先级：`baseline.confirm` 显式传入的 `delivery_mode` → `project.policy.delivery_mode` → **默认 `"quality"`**（未要求快速出原型时，默认更认真地供给高质量设计与体验）。
     - `delivery_mode` 持久化在项目记录 `project["delivery_mode"]`（不篡改已冻结 `baseline` 对象字节，保持历史 `baseline.confirm` 100% 向后兼容），并透传至 `project.status`（`project.delivery_mode`）、`project.brief`（`project_summary.delivery_mode`）与冻结 `task.context`（`inputs["delivery_mode"]`）。
  2. **结构化设计条目（`design_decisions`）与可追溯验证计划（`verification_plan`）**：
     - 在 `oracle.register`、`oracle.draft`、`oracle.apply_decomposition`（及 `coco-workpacks` v1 可选顶层字段，`controller/architect.py`）新增 100% 向后兼容的可选字段：
       - `design_decisions`：对象数组，每项含必填非空字符串 `id`、`topic`、`decision`、`rationale`，必填非空字符串数组 `satisfies_constraints`（对应所满足或增强的需求/规格约束标识），以及可选非空字符串 `reference`（所参考的行业规范、HCI 原则或标准案例）。
       - `verification_plan`：对象数组，每项含必填非空字符串 `id`、`outcome`（可观察行为或体验结果）、必填非空字符串数组 `covers`（引用规格约束 ID 或 `design_decisions` 的 `id`）、必填枚举 `layer`（`"unit" | "integration" | "browser" | "manual"`），以及可选非空字符串 `prunes_redundant`（说明因更强设计不变量而剪枝的冗余低层验证，如“井盖原则”中圆形设计自动蕴含防掉落约束）。
     - **井盖原则覆盖校验（当提供 `design_decisions` 或 `verification_plan` 时生效）**：
       - 拒绝重复 `id`、缺必填字段、空白字符串、未知字段或非法 `layer`（`INPUT_INVALID`）。
       - 当同时提供 `design_decisions` 与 `verification_plan` 时，**每一条已采纳的 `design_decisions[i].id` 必须被至少一条 `verification_plan` 条目的 `covers` 覆盖**；存在未被测试计划覆盖的已采纳设计条目时以 `INPUT_INVALID` 拒绝（确保“一旦采纳写入规格/Oracle，后续必须验证”）。
       - `oracle.apply_decomposition` 若未在 payload 中显式覆盖 `design_decisions` / `verification_plan`，自动从 `coco-workpacks` JSON 块提取并透传至 `oracle.register` 持久化。
     - 已冻结 Oracle 将 `design_decisions` 与 `verification_plan` 持久化并经 `controller/context.py` 注入 `inputs["oracle_design_decisions"]` 与 `inputs["oracle_verification_plan"]`（省略时零变化，完全兼容既有 `intent_decisions` 与 `acceptance_checks`）。
- **验收标准**：新建项目默认 `delivery_mode == "quality"`；`baseline.confirm(..., delivery_mode="prototype")` 可显式切为原型模式并透传至 `project.status`、`project.brief` 与 `task.context`；非法 `delivery_mode` 报 `INPUT_INVALID`；带完整 `design_decisions` + `verification_plan` 的 `oracle.register` / `oracle.apply_decomposition` 持久化并透传至 Worker `task.context`，而存在未覆盖 `design_decision.id` 时明确报 `INPUT_INVALID`。
- **来源**：2026-12-08 用户双模式与井盖原则要求；状态 `approved / complete`（M14 最终代码候选 `8278c3f`，待人类试用与 `verified`）。

## COCO-BETA-R49 世界知识工匠提示、角色差异化渲染与反过度防御测试剪枝

- **要求（`adapters/cli_harnesses.py`、`controller/architect.py`、`skills/SKILL.md`、`skills/roles/{leader,test,develop,integrate}.md`、`README.md`）**：
  1. **模式与角色感知的 Worker Prompt 渲染（`adapters/cli_harnesses.py:_build_prompt`）**：
     - 在 `Confirmed Baseline Requirements:` 之后立即渲染 `Delivery Mode: quality`（或 `prototype`），并在 `Reviewed Oracle:` 之前渲染 `Adopted Design Decisions:` 与 `Verification Plan (Pruned & Traceable):`（若有）。
     - 修复 `codex_exec` 提示词此前忽略角色工匠引导的缺口，按 `(role, kind, delivery_mode)` 注入精炼的领域无关行为规范：
       - **`(test, analysis)`（`t-oracle`）在 `quality` 模式**：主动运用世界知识、人机交互原则与成熟工程/视觉规范，提出高收益、低成本且不违背基线约束的 `design_decisions` 写入 `coco-workpacks`；对包含交互式 UI 的基线，注入 10 条领域无关 HCI 准则（5 秒价值表达与信任提示、零摩擦首用与开箱即用默认值/示例、输入点前置防错、主操作置于输入路径末端或吸底/吸顶禁止往返滚屏、单视图唯一视觉主按钮、空态预展结果心智模型且不挤压输入首屏、核心输入与主操作首屏平衡、少项用可见卡片/分段识别优于下拉记忆、三级字号与克制温暖层级、并列实体对称控制与可修复状态提示），并明确**鼓励采用正常可运行的 Web 服务架构（配合托管 `ui_probe.server`），禁止为迁就静态文件探针而降级前端架构**；在 `coco-workpacks` 中为重交互 UI/体验工作包路由更高推理档位（如 `ultra` / `high`），并产出精简、1:1 可追溯的 `verification_plan`，**明确指示剪枝等价输入/失败变体与已被设计条目蕴含的冗余防御性测试**。
       - **`(test, analysis)` 在 `prototype` 模式**：在满足显性基线约束下选用最简可行实现，不追加额外设计条目，仅规划覆盖显性基线约束的最小必要验证计划。
       - **`(test, verification)`（`t-test`）**：严格按 `Verification Plan` 1:1 编写高信噪比测试，主动对抗模型过度防御/过度测试倾向——将等价输入与异常变体合并为表驱动/参数化用例，剪枝重复样板与已被更强契约蕴含的低层冗余用例，每条用例须有独立失败信号，同时严守真实安全边界、数据完整性与核心用户主路径覆盖。
       - **`(develop, change)`（`t-dev-*`）**：在 `quality` 模式下对 `owned_paths` 内的产品质感与可用性负全责——严格落实 `Adopted Design Decisions`，主动确保首用零阻塞、主操作就近无往返滚屏、合理空间密度与克制微交互，不写无契约依据的防御性样板堆砌；在 `prototype` 模式下简洁直接达成基线契约。
     - `controller/architect.py` 的离线 `coco-architect decompose` 提示词同步支持 `delivery_mode`（`--mode quality|prototype`，默认 `quality`）并与上述 `coco-workpacks` v1 扩展字段及 HCI / 测试剪枝准则共享同一契约。
  2. **技能手册与角色页对齐**：更新 `skills/SKILL.md`、`skills/roles/{leader,test,develop,integrate}.md` 与 `README.md`，完整说明 `quality`（默认）/ `prototype` 双模式、井盖原则、主动 HCI/规范参考、反过度测试剪枝与托管真服务 `ui_probe.server`，同时 100% 保留 M6–M13 全部契约锚点且零项目特异性过拟合词。
- **验收标准**：`_build_prompt` 在 `quality` 模式下渲染 `Delivery Mode: quality`、`Adopted Design Decisions:`、`Verification Plan`、HCI 准则与反过度测试剪枝指引；在 `prototype` 模式下渲染 `Delivery Mode: prototype` 与最小显性约束指引；`skills/*` 通过全部既有 M6/M7/M10/M11/M12/M13 锚点与防过拟合检测，`managit check --root .` 0 错误。
- **来源**：2026-12-08 用户世界知识与反过度测试反馈及 Codex/Opus 根因分析；状态 `approved / complete`（M14 最终代码候选 `8278c3f`，待人类试用与 `verified`）。

## COCO-BETA-R50 托管真服务 `ui_probe` 与领域无关 HCI 人体工学审计

- **要求（`controller/ui_probe.py`、`controller/local_verification.py`、`controller/command_contracts.py`、`mcp_facade.py`）**：
  1. **`verification.local` / `wave.advance` 托管真服务 `ui_probe.server` 模式**：
     - 扩展 `ui_probe` 配置对象，要求 `html` 与 `server` **二选一互斥**（同时传入或均缺省报 `INPUT_INVALID`）：
       - 保留既有静态模式 `{"html": "<repo-rel-path>", "inline_assets": true|false, ...}` 100% 兼容。
       - 新增托管服务模式 `{"server": {"argv": ["..."], "ready_path": "/", "path": "/", "startup_timeout_seconds": 15, "port_env": "PORT", "host_env": "HOST", "env": {}}, "viewports": [...], "audit": true, "strict_ergonomics": false, "eval_js": ...}`。
     - 安全与进程隔离校验：
       - `server.argv` 必须为非空字符串数组（无空白首项、无 NUL）；`ready_path` / `path` 必须以 `/` 开头且不含 `..` / `\r` / `\n` / NUL；`startup_timeout_seconds` 为 `1..60` 有限数字（默认 `15`）；`port_env` / `host_env` 为合法环境变量名；可选 `env` 为非敏感字符串映射（拒绝含 `TOKEN`/`SECRET`/`PASSWORD`/`API_KEY` 键名）。
       - 在隔离合并目录 `repo` 中分配独占空闲 `127.0.0.1` 回环端口，以独立进程组（`start_new_session=True`）和剥离宿主密钥的洁净环境变量（注入 `HOST=127.0.0.1`、`PORT=<free_port>`、`HOME`/`TMPDIR` 指向 `scratch`）启动 `server.argv`，轮询 `http://127.0.0.1:<port><ready_path>` 至返回 HTTP `<500` 或超时，对 `http://127.0.0.1:<port><path>` 执行 `coco-ui-probe --url ...`，并在 `finally` 中**始终对整个进程组执行优雅终止与强杀清理（`os.killpg` SIGTERM → SIGKILL）**，严防孤儿服务进程残留。
       - 探针结束后复验合并工作树未被篡改，回执脱敏临时路径；启动失败、超时或探针不通过时以 `failure_class="VERIFICATION_UI_PROBE_FAILED"` 返回结构化失败回执，并支持确定性 `suspect_develop_task_ids` 归因。
  2. **客观领域无关 HCI 人体工学审计（`controller/ui_probe.py`）**：
     - 保留既有全部 `audit` 字段与既有硬门禁不变，新增 `--strict-ergonomics` CLI 开关（及 `ui_probe.strict_ergonomics` 布尔配置，默认 `false`）与结构化 `audit["ergonomics"]`（在 `scrollTo(0, 0)` 后采集）：
       - 含 `applicable`（页面存在 `>=3` 个可见表单控件或 `>=2` 个并排主区域时为 `true`，简单静态页免误报）、`primary_cta`（定位主操作按钮及其几何/吸顶/禁用/遮挡/首屏状态）及 `signals` 数组（每项 `{id, severity, message, evidence_selector}`）。
       - **确定性硬缺陷（始终阻断 `audit_passed=false`）**：`H2_OCCLUDED_CTA`（主 CTA 中心点被遮挡）与 `H5_RENDER_LEAK`（可见文本泄露 `\b(undefined|NaN)\b` 或 `[object Object]`）。
       - **人体工学告警信号（默认写入 `audit["ergonomics"]["signals"]` 与 `audit["ergonomics_warnings"]` 供 Leader/Develop 审阅；当启用 `strict_ergonomics=true` 时，核心人体工学缺陷升级为阻断 `audit_issues`）**：
         - `A1_SCROLL_BACK`（主 CTA 位于首控件上方且末控件超出其下方 `>0.25*vh` 或跌出首屏，精准捕获“往下填再滚回顶部点确定”反模式）；
         - `A4_FOCAL_COUNT`（首屏高饱和填充主按钮为 0 个或 >3 个）；
         - `A7_BARREN_REGIONS`（无控件/极少文本的大面积空壳区域超过首屏控件区域）；
         - `A8_BLANK_CANVAS`（`>=50%` 可见文本输入域既无默认值 `value` 也无 `placeholder` 引导）；
         - `A9_DISABLED_NO_REASON`（主 CTA 禁用但无 `aria-describedby`/`title` 或同行说明文本）；
         - `H1_CLIPPED_LABEL`（标签/按钮文本被非 ellipsis 裁切）、`H3_SMALL_TARGET`（任意视口非行内链接的可见交互控件 `<24px` WCAG 2.5.8）、`H4_UNNAMED_CONTROL`（无标签/无 `aria-label`/`title` 表单控件）。
- **验收标准**：托管 `ui_probe.server` 在隔离合并树上拉起真实本地 HTTP 服务、通过双视口 WebKit 渲染审计并在退出后确认子进程已完全终止（0 残留）；含 `undefined` 泄露页面被 `H5_RENDER_LEAK` 硬阻断；含“顶栏主按钮 + 底部表单”的往返滚屏页面与空白无引导表单页面在 `audit.ergonomics.signals` 中分别命中 `A1_SCROLL_BACK` 与 `A8_BLANK_CANVAS`，且在 `strict_ergonomics=true` 下阻断 `audit_passed=false`；干净页面全通过且既有全部测试零回归。
- **来源**：2026-12-08 Claude Opus 5.5 视觉诊断与 Codex 托管探针建议；状态 `approved / complete`（M14 最终代码候选 `8278c3f`，待人类试用与 `verified`）。

## COCO-BETA-R51 关键路径优先调度与波次阶段耗时遥测

- **要求（`controller/core.py`、`controller/daemon.py`、`controller/intent.py`）**：
  1. **LPT 关键路径优先派发（`task.batch_dispatch` / `wave.advance`）**：当本波待派发 `READY` 任务超过当前可用并发槽位（或按序提交）时，按推断计算量/复杂度降序排列（推理档位权重 `ultra > high > xhigh_fallback/default > medium > low`，同档位下 `develop/change` 优先于轻量任务，再按稳定顺序保序），让最重的核心/UI 工作包第一时间抢占并发槽，缩短整波尾延迟。
  2. **结构化阶段耗时遥测**：`wave.advance` 回执新增 `result["timings"] = {"dispatch_ms": int, "wait_ms": int, "verify_ms": int, "total_ms": int}`（非负整数毫秒），并在 `project.brief` 的 `project_summary` 中透传轻量 `delivery_mode` 与已完成波次/尝试耗时概览，无需翻查原始日志即可定位真实瓶颈。
  3. **向后兼容**：严格保持 M12/M13 的 `wave.advance`、`task.batch_dispatch`、`project.wait` 与 `oracle.apply_decomposition` 全部契约行为与既有测试零回归。
- **验收标准**：`task.batch_dispatch` 在 `max_tasks=2` 且同时存在 `medium` 与 `ultra`/`high` 就绪任务时，优先派发更高推理档位的重任务；`wave.advance` 返回完整非负 `timings` 四字段且幂等重放保持一致；全量回归 0 失败。
- **来源**：2026-12-08 A/B #4 关键路径耗时归因；状态 `approved / complete`（M14 最终代码候选 `8278c3f`，待人类试用与 `verified`）。
