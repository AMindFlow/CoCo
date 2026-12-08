---
summary: 记录 CoCo 基于已确认 v1.0 基线与内测交付规划的阶段路线图、交付物、退出条件与未决决策。
read_when:
  - 确认 CoCo 当前所处里程碑阶段、验收退出条件或阶段切换时机
  - 排期后续工作包或核对阶段与需求/规格的归属关系
  - 调整远期规划、里程碑顺序或记录待拍板的规划决策
---

# 项目路线图（Roadmap）

## 愿景与最终目标

- 长期定位、范围边界与技术基线以 [项目概述](overview.md) 为单一事实来源；v1.0 产品需求与系统架构基线见 [需求规格](Multi_Agent_Delivery_Requirements.md) 与 [系统设计](Multi_Agent_Delivery_Design.md)。
- **核心交付目标**：先完成 CoCo 仓库自身向 `managit` 治理基线的迁移，再按“内测可靠性整改 → 首次本地端到端闭环 → 意图接口与跨宿主资源工作台 → 远端高保障交付与发布”的顺序推进可人工试用、可真实复验的 CoCo v1.0 交付。

## 阶段进度表

| 阶段 | 阶段目标与关键交付物 | 验收退出条件 | 关联需求 / 规格 | 状态 |
| --- | --- | --- | --- | --- |
| G0 · 治理迁移 | CoCo 开发仓正式采纳 `AMindFlow/managit`（`9f44dbe`）：统一根/局部规则、维度规格映射、双路径交接、修复断链并保持历史证据可查 | 独立迁移分支与提交、原/迁后 `managit check`（迁后 0 错误）、独立 `GPT-6 Astra medium` 静态复核回执 | `docs/specs/spike/controller.md`、`docs/specs/spike/github-baseline.md` | 技术完成（已合入 `feature/controller-v1 @ 8202242`，待最终人审） |
| M0–M1 · 内测基线与可靠启动 | 固定内测包基线，整改 `0755/0700` 权限前置与启动漏槽、结构化字段级输入错误、`stop/health/--help/Esc` 运维入口 | 0755/0700 正反例、启动与记账间崩溃窗口、输入报错字段路径与恢复不变式均可独立复验；未知写入仍只读对账 | `COCO-BETA-R1`～`R3`（映射 `COCO-CTRL-001/002/004`、`COCO-GH-001/003`） | 技术完成（`feature/controller-v1 @ 28c4fc0`，64 项新契约与全量 586 项测试通过，双向复核 PASS，待人工 `verified`） |
| M2 · 首次本地端到端交付 | 补齐本地验证终点、独立 Test/Develop 组合验收、macOS Seatbelt 下受控代提交、`oracle_object_ref` 透传与内置 CLI 适配，在真实 Mac 跑通 `textproc` 本地结单 | 无远端环境下独立 Oracle/Tests + Develop 组合交付合规 diff、本地结单回执与负例拦截全部通过，供用户试用（暖环境目标 5 分钟） | `COCO-CTRL-003`、`COCO-CTRL-004`、`COCO-CTRL-006`、`COCO-BETA-R4`～`R7` | 技术完成（`feature/controller-v1 @ 41cc259`，58 项 M2 契约 + 全量 644 项测试通过，实机 `codex exec` `76.11s` `26/26` `completed_local`，双向复核 PASS，待人工试用与 `verified`） |
| M3 · 意图接口与资源工作台 | 实现 `task.dispatch` / `project.wait` / `project.brief` 与本地资源控制台（Claude Opus 5.5 UI）；支持从单一 `agy` 会话统一调度原生、Codex 与 DSH/本地辅助并热改配置 | 修改资源不打断在飞作业；纯等待 0 轮询；简报清晰展示证据缺项、额度来源与待决定项；跨家审查回执绑定真实作者与候选 SHA | `COCO-CTRL-002`、`COCO-CTRL-004`、`COCO-BETA-R8`～`R10` | 技术完成（`feature/controller-v1 @ fa105b5`，58 项 M3 契约 + 全量 702 项测试 `689 passed, 13 skipped` 通过，三家异家复核全部 `PASS`，待人工试用与 `verified`） |
| M4 · 远端高保障交付与发布 | 渐进支持普通 PR/CI（Tier 2 `L2_pr_merge`/`L2_ready_pr`、`github.capabilities`、`coco-github-setup --tier`）与原生 Merge Queue 强保障档及统一候选发布门禁 `candidate.evaluate` | 71 项 M4 契约与全量 773 项测试通过，双向异家只读复核 `PASS`；最终真仓试用、`verified` 与 `main`/同字节 Release 晋升由人类决策 | `COCO-CTRL-005`～`010`、`COCO-GH-001`～`004`、`COCO-BETA-R11` | 技术完成（`feature/controller-v1 @ c1bf8f6`，71 项 M4 契约 + 全量 773 项测试 `760 passed, 13 skipped` 通过，双向异家复核 `PASS`，待人工试用、`verified` 与 `main`/Release 拍板） |
| M5 · Beta 2 首跑闭环与真实可用性 | 基于首轮外部用户盲测反馈（F01–F10）：补齐 `command.list` 与完整契约、`resources.bootstrap_local` 本地真实探活、`doctor` 本地/远端分层、`coco-console` 真实 Dry-Run/模型解包/空项目引导/实时连接修复与随包首跑手册 | 干净临时目录仅凭试用包可一次跑通注册→基线→计划→独立 Test/Develop→真实 bug 拦截→控制台 Dry-Run→停机，全量回归与异家审查 PASS，打包 Beta 2 交付二轮盲测 | `COCO-BETA-R12`～`R15` | 技术完成（`feature/controller-v1 @ 39d5c31`，二轮盲测跑通真实 Worker 产出并暴露 C01–C10，已转入 M6） |
| M6 · Beta 3 真实受管闭环与控制台可信预览 | 基于二轮外部用户盲测反馈（C01–C10）：修复真实 Runner Oracle 冻结与 Develop 可读透传、`verification.local` 解释器隔离与缺 `pytest` 恢复、控制台真实响应解包与一次性 `/auth?ticket`、前置条件感知的 `next_actions` 与运维契约/文档对齐 | 独立发行包真实跑通 Test/Oracle → 冻结 → Develop → `verification.local`（正常/注入 Bug 失败/修复恢复）闭环、控制台 `2→3→2` 真实差异预览与一次性票据验收、全量回归与异家审查 PASS，交付三轮盲测 | `COCO-BETA-R16`～`R19` | 技术完成（`feature/controller-v1 @ a65ef2f`，三轮盲测打通首轮 57 项测试闭环、Bug 拦截与控制台/MCP，并暴露重试与二轮演进问题，已转入 M7） |
| M7 · Beta 4 重试修复闭环与同项目二轮演进 | 基于三轮外部用户盲测反馈（P0-01/P1-01/P1-02/P2-01～05）：修复同工作区重试 `runner_commit` 接收、`workspace.prepare` 本地前置确定失败、`change.*`/`decision.submit`/`feedback.*` 完整公开契约与二轮计划演进、Oracle 完成引导/本地完成态/活动与预览、`COCO_HOME/tmp` 与无污染提示 | 同任务真实完成“失败拦截 → `task.retry` → 受管 `runner_commit` 修复 → 重新通过”且保留独立双回执；同项目仅凭公开契约完成二轮追加迭代；全量回归与双向异家审查 PASS，打包 Beta 4 交付四轮盲测 | `COCO-BETA-R20`～`R23` | 技术完成（`feature/controller-v1 @ a9d1352`，四轮盲测 0 P0、通过首轮 217/二轮 298/Bug 门禁/4 回执/控制台/MCP，并暴露 P1-01/02 与 P2-01～03，已转入 M8） |
| M8 · Beta 5 原生重试上下文、流式可观测与交付物化 | 基于四轮外部用户盲测反馈：为 `task.retry` 冻结并透传失败回执/原因上下文、代码任务零 Git 产出 fail-closed 与一致恢复入口、`change.propose` `edits` 嵌套契约与三态示例、实时流式日志与心跳分层语义、资源来源透明化、零 `.pyc` 卫生、Markdown Oracle 预览与 `verification.materialize_local` 可运行交付定位 | 同一缺陷连续 3 次完成原生 `FAILED → task.retry → 同工作区 dispatch → PASSED`；零 Git 产出进入 `BLOCKED` 且简报给出可执行恢复；仅凭契约一次提交增/改/退三类变更；运行中实时流式日志与心跳可见；提交零 `.pyc` 且完成态可定位可运行交付目录与集成状态；全量回归与双向异家审查 PASS，打包 Beta 5 交付五轮盲测 | `COCO-BETA-R24`～`R27` | 技术完成（`feature/controller-v1 @ ba1a386`，五轮盲测 0 P0、1,636 passed、5 份回执并暴露 2 P1 + 3 P2，已转入 M9） |
| M9 · Beta 6 跨轮集成、Runner 可靠性与 MCP 接入闭环 | 基于五轮外部用户盲测反馈：目标分支感知的 `git cherry` 无冲突跨轮集成命令、macOS Runner `killpg EPERM` 竞态根治与 `LOST` 阶段化诊断、`delivery-mcp --home` 及 `credential.issue`/`session.bind`/`session.yield` 完整契约、二轮共享基线前置对齐与防呆、收集错误/`PR_TREE_MODE_UNSUPPORTED` 根因摘要及验证隔离结构化回执 | 跨轮未集成+两轮重试推荐集成命令一次 `exit 0` 无冲突且树相等；zombie `killpg EPERM` 不再误判 `LOST` 且任何 `LOST` 带阶段/诊断引用；全新 `COCO_HOME` 仅按契约与 README 完成 `delivery-mcp --home` 认证只读调用；二轮错基线在 `task.dispatch` 即被拦截；收集错误与符号链接拒绝首屏见根因；全量回归与双向异家审查 PASS，打包 Beta 6 交付六轮盲测 | `COCO-BETA-R28`～`R31` | 技术完成（`feature/controller-v1 @ da3eec4`，六轮盲测 0 P0、0 P1、200 passed、跨轮零冲突集成并暴露 P2-01～03，已转入 M10） |
| M10 · Beta 7 简报零冲突幂等与精准 Oracle 预览 | 基于六轮外部用户盲测反馈：为 `project.brief` `next_actions` 全部写命令生成零冲突幂等 `request_id`；为多文件 git_commit Oracle 实现自动消歧与可选显式 `document_path` 绑定并在控制台透传文档路径；统一 MCP 鉴权时点说明与 `SKILL.md` 首跑配置示例 | 两轮 + 1 次 retry 照抄 `project.brief` 派发与验收命令 0 次 `STATE_CONFLICT` 且重复提交保持幂等；V1/V2 共存提交下 V1 与 V2 Oracle 预览准确区分且支持显式 `document_path`；全量回归与双向异家审查 PASS，打包 Beta 7 交付七轮盲测 | `COCO-BETA-R32`～`R33` | 技术完成（`feature/controller-v1 @ 6a747b2`，七轮盲测 `YES`） |
| M11 · Beta 8 低摩擦协调与概率质量保证循环 | 基于 Beta 7 七轮盲测与 A/B 对照实验归因：终态阻塞 `project.wait`（含 `include_brief`）与 `REGISTER_ORACLE`/`WAIT_FOR_TASKS` 闭环、`codex_exec` 默认 `--disable multi_agent` 防套娃、多生态原生 `verification.local`（`pytest` + `node --test`）、Oracle 意图/验收锁定与同规格热修 `oracle.bind`、内置零依赖离屏渲染探针 `coco-ui-probe` 与精简技能 | M11 全部独立契约与全量回归通过、双向异家审查 PASS、打包 Beta 8 洁净室自检通过，并在高难度新 Demo 上完成 `CoCo Beta 8 vs managit` 对照验证 | `COCO-BETA-R34`～`R38` | 技术完成（`feature/controller-v1 @ 7d6909e`，14 项独立契约 + 8 项加固回归 + 全量 `1036 passed, 13 skipped` 通过，双向异家审查 PASS，A/B #2 已完成待人工体验） |
| M12 · Beta 9 并行任务拆解与多模块组合验证 | 基于 A/B #2 串行单体与外层轮询归因：N 路并行多 Develop `verification.local`、批量派发 `task.batch_dispatch`、波次终态阻塞 `wave_terminal`、本地候选冻结 `candidate.freeze_local`、高智力子代理拆解 `oracle.apply_decomposition`+`coco-architect` 与分层推理路由、`deliveryctl --compact` 与 `coco-ui-probe --viewports --audit` | M12 独立契约与全量回归通过、双向异家审查 PASS、打包 Beta 9 洁净室自检通过，并在新 Demo 上完成 `CoCo Beta 9 vs managit` A/B #3 性价比对照验证 | `COCO-BETA-R39`～`R43` | 技术完成（`feature/controller-v1 @ 05d5eb5`，14 项独立契约 + 19 项加固回归 + 全量 `1069 passed, 13 skipped` 通过，双向异家审查 PASS，A/B #3 验证 58/58 测过且并行 Worker 算力低 62%，已转入 M13） |
| M13 · Beta 10 复合波次推进与零盲区只读 Oracle | 基于 A/B #3 外层开销与 `t-oracle` 三次重跑归因：单调用 `wave.advance`（派发+等待+自动组合验证）、`suspect_develop_task_ids` 故障归因与 `task.retry` 阶梯升档/本地完成态微调重开、`verification.local` 可选 `ui_probe` 门禁、基线正文注入与只读 `analysis` 契约保护及极简 2 波次技能对齐 | M13 独立契约与全量回归通过、双向异家审查 PASS、打包 Beta 10 洁净室自检通过，并在第二领域 Demo（AI 提示词实验室与双模型盲测工作台）完成 `CoCo Beta 10 vs managit` A/B #4 跨领域性价比对照 | `COCO-BETA-R44`～`R47` | 技术完成（`feature/controller-v1 @ 05e7e4a`，全量 `1089 passed, 13 skipped` 0 失败，A/B #4 首次实现总 Token -44.3%，人工验收暴露 UX/测试剪枝缺口已转入 M14） |
| M14 · Beta 11 世界知识设计与精准测试剪枝 | 基于 A/B #3/#4 人类体验与联合根因分析：`quality`（默认）/`prototype` 双交付模式与井盖原则 `design_decisions`/`verification_plan` 追溯、模式/角色感知的 HCI 工匠提示与反过度防御测试剪枝、托管真服务 `ui_probe.server` 与客观人体工学审计及 LPT 关键路径调度与耗时遥测 | M14 独立契约与全量回归通过、双向异家审查与防过拟合审计 PASS、打包 Beta 11 洁净室自检通过，并在复用 Demo 上完成 `CoCo Beta 11 vs managit` A/B #5 体验与综合效率对照 | `COCO-BETA-R48`～`R51` | 技术完成（`feature/controller-v1 @ 8278c3f`，全量 `1117 passed` + M11–M14 `103 passed` 0 失败，A/B #5 实现测试剪枝 37→9 与 `strict_ergonomics` PASS，人工验收指出美术/易用性逊于 `managit` 已转入 M15） |
| M15 · Beta 12 优秀设计样例与视觉复核闭环 | 基于 A/B #5 人类裁定与 Opus/Codex 诊断：版本化命名设计参考目录、`design_brief` 与行为/工艺分层、托管 PNG 截图安全持久化与 `verification.screenshots`/`review.record_visual` 冻结门禁、视觉布局与控件工艺遥测及样例驱动低重入工作流 | M15 独立契约与全量回归通过、双向异家审查与防过拟合审计 PASS、打包 Beta 12 洁净室自检通过，并在 `PromptLab Arena` 上完成 `CoCo Beta 12 vs managit` A/B #6 体验与综合效率对照 | `COCO-BETA-R52`～`R55` | 技术完成（`feature/controller-v1 @ da99b4a`，全量 `1132 passed, 13 skipped` 0 失败，A/B #6 实测达成双视口 0 告警，已转入 M16） |
| M16 · Beta 13 可配置设计哲学与异步唤醒信号量 | 基于 A/B #6 人类裁定与 8 条架构意见：去偏置可配置设计哲学（含实体/液态玻璃美学原则）与需求覆盖校验、可扩展异步波次回调唤醒（`codex`/`agy`）与部分授额/分批归还信号量租约、五处状态机摩擦清零及沙箱内受管真浏览器 Mock 数据 UI 自测 | M16 独立契约与全量回归通过、双向异家审查与防过拟合审计 PASS、打包 Beta 13 洁净室自检通过，并在新领域 `Release Inspector` 上完成 `CoCo Beta 13 vs managit` A/B #7 体验与综合效率对照 | `COCO-BETA-R56`～`R59` | 技术完成（`feature/controller-v1 @ 4a76892`，13 项独立契约 + 10 项加固回归 + `de2352f` 全量 1,152 passed 与 `4a76892` 89 项复验 0 失败，双向异家审查与防过拟合审计 PASS，A/B #7 无外层命令提示词自发启用 `tactile_glass`/原生信号量租约/`coco-ui-mock-preview`，PTY 等待轮次 53→0、总耗时 36m18s→21m34s、双视口 0 告警，待人工体验与 `verified`） |

## 当前聚焦阶段

- **当前阶段**：**M16（Beta 13，`COCO-BETA-R56`～`R59`）已达成技术完成（`approved / complete`，候选 `4a76892`）**，洁净室试用包 `/tmp/coco-trial-bundle-v13` 自检与 A/B #7 `Release Inspector` 双臂对照实测闭环完成，待人类远程验收两站点体验并拍板下一步或 `verified`/晋升。
- **规划边界**：每次聚焦 1～3 个高内聚工作包，实质产品改动须在 `docs/specs/spike/` 明确验收条款并经独立 Test 先行编写 Oracle/Tests、Leader 复核后再启动实现；远期阶段（M3–M4）不提前编写推测性实现任务。
- **阶段同步**：阶段切换后同步更新 [当前状态](current-state.md) 与 [需求总览](../requirements/overview.md)；规格生命周期遵循 [SDD 流程](../workflow/sdd.md)。

## 未决规划决策

- **主分支合并策略**：`feature/controller-v1`（[PR #1](https://github.com/AMindFlow/CoCo/pull/1)）与 `docs/adopt-managit` 如何合入 `feature/controller-v1` 或 `main`，须待人工审阅确认（当前无 `main` 合并授权）。
- **既有演示仓遗留项**：Codex 演示仓 PR #2 的 `UNKNOWN` 补偿推送、DSH Candidate 冻结后的晋升与 AC-010 固定 Prompt 平台能力核验，仍需人类在具体证据与权限确认后拍板。
