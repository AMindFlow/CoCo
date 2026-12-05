---
summary: 汇总 CoCo 活跃需求登记、维度规格映射、批准来源状态及原始需求基线材料索引。
read_when:
  - 新增、梳理、拆分或追溯 CoCo 需求、批准记录与 GitHub Issue
  - 查找需求编号与维度规格、历史切片或原始基线文档的对应关系
  - 检索 docs/requirements/sources/ 下的不可变原始需求快照
---

# 需求总览

> 本文件作为 CoCo 完整需求登记与原始输入索引。具体要求与验收条件以 `docs/specs/` 对应维度规格为准；阶段规划见 [项目路线图](../project/roadmap.md)，流程见 [SDD 流程](../workflow/sdd.md)。历史上 v1.0 需求未逐条建独立 GitHub Issue，当前以 [PR #1](https://github.com/AMindFlow/CoCo/pull/1) 与原切片批准记录为权威来源，Issue 编号标记为“待同步”，进度与优先级后续按 `managit` 路由到 GitHub Issues / Projects。

## 需求登记表

| 需求 / 规格编号 | 概要 | 所属阶段 | 状态 | GitHub Issue / 批准来源 | 关联规格 | 原始材料 / 证据 |
| --- | --- | --- | --- | --- | --- | --- |
| `COCO-CTRL-001` | 项目隔离、版本 CAS、幂等、合法状态机与事务恢复（原 `AC-001`） | v1.0（M1） | 进行中（`approved / in_progress`） | 待同步 Issue；2026-11-30 v1.0 基线批准 / [PR #1](https://github.com/AMindFlow/CoCo/pull/1) | [controller.md](../specs/spike/controller.md#coco-ctrl-001-项目隔离状态机与事务恢复) | [原切片](../specs/spike/controller-v1/spec.md)、[需求规格](../project/Multi_Agent_Delivery_Requirements.md) |
| `COCO-CTRL-002` | 配置兼容、原子容量、启动不确定性、有界 fallback 与无损迁移（原 `AC-002`） | v1.0（M0–M1/M3） | 进行中（`approved / in_progress`） | 待同步 Issue；2026-11-30 v1.0 基线批准 / [PR #1](https://github.com/AMindFlow/CoCo/pull/1) | [controller.md](../specs/spike/controller.md#coco-ctrl-002-资源配置并发容量与有界回退) | [原切片](../specs/spike/controller-v1/spec.md)、[系统设计](../project/Multi_Agent_Delivery_Design.md) |
| `COCO-CTRL-003` | 局部规则、固定规格快照、Oracle 前置、独立 PR 与上下文预算（原 `AC-003`） | v1.0（M1–M2） | 进行中（`approved / in_progress`） | 待同步 Issue；2026-11-30 v1.0 基线批准 / [PR #1](https://github.com/AMindFlow/CoCo/pull/1) | [controller.md](../specs/spike/controller.md#coco-ctrl-003-项目规则规格快照与-oracle-前置) | [原切片](../specs/spike/controller-v1/spec.md) |
| `COCO-CTRL-004` | 独立 daemon、CLI/MCP 双接口、受控进程/重启恢复与持续协调（原 `AC-004`） | v1.0（M1–M3） | 进行中（`approved / in_progress`） | 待同步 Issue；2026-11-30 与 2026-12-02 同机重启提案 `1fc75921` 批准 | [controller.md](../specs/spike/controller.md#coco-ctrl-004-本地服务双接口受控进程与恢复) | [原切片](../specs/spike/controller-v1/spec.md)、[验证合同](../specs/spike/controller-v1/design.md) |
| `COCO-CTRL-005` | GitHub 角色身份、版本化证据、独立 PR、Candidate 门禁与报告（原 `AC-005`） | v1.0（M4） | 进行中（`approved / in_progress`） | 待同步 Issue；2026-11-30 与 2026-12-01 Review 兼容方案批准 | [controller.md](../specs/spike/controller.md#coco-ctrl-005-github-工程闭环与-candidate-门禁) | [原切片](../specs/spike/controller-v1/spec.md)、[验证合同](../specs/spike/controller-v1/design.md) |
| `COCO-CTRL-006` | 反馈先补测、候选绑定批准、同字节发布、闭合恢复与只读接管（原 `AC-006`） | v1.0（M2/M4） | 进行中（`approved / in_progress`） | 待同步 Issue；2026-11-30 v1.0 基线批准 / [PR #1](https://github.com/AMindFlow/CoCo/pull/1) | [controller.md](../specs/spike/controller.md#coco-ctrl-006-验收反馈同字节发布与便携交接) | [原切片](../specs/spike/controller-v1/spec.md)、[交接证据](../project/handoff/2026-12-02/README.md) |
| `COCO-CTRL-007` | Codex Desktop 与 DSH Desktop 独立真实微型交付验收（原 `AC-007`） | v1.0（M4） | 进行中（`approved / in_progress`） | 待同步 Issue；2026-12-01 用户追加 Desktop 验收批准 | [controller.md](../specs/spike/controller.md#coco-ctrl-007-双-desktop-真实微型交付验收) | [原切片](../specs/spike/controller-v1/spec.md)、[任务清单](../specs/spike/controller-v1/tasks.md) |
| `COCO-CTRL-008` | 同项目暂停收束后修订策略或 Spec Profile revision（原 `AC-008`） | v1.0（M3–M4） | 进行中（`approved / in_progress`） | 待同步 Issue；2026-12-01 用户确认 `5e2c275` 合同边界 | [controller.md](../specs/spike/controller.md#coco-ctrl-008-同项目策略与-profile-修订) | [原切片](../specs/spike/controller-v1/spec.md)、[验证合同](../specs/spike/controller-v1/design.md) |
| `COCO-CTRL-009` | 同项目终态后按新阶段标识与受保护目标另建 `DRAFT` run（原 `AC-009`） | v1.0（M4） | 进行中（`approved / in_progress`） | 待同步 Issue；2026-12-01 用户确认 `5e2c275` 合同边界 | [controller.md](../specs/spike/controller.md#coco-ctrl-009-同项目多阶段-run-切换) | [原切片](../specs/spike/controller-v1/spec.md)、[验证合同](../specs/spike/controller-v1/design.md) |
| `COCO-CTRL-010` | 固定格式 Review findings 解析、单轮反馈/复核与 Leader 裁定（原 `AC-010`） | v1.0（M4） | 进行中（`approved / in_progress`，真实服务阻断） | 待同步 Issue；2026-12-01 侧会话 `01a23008` 确认 | [controller.md](../specs/spike/controller.md#coco-ctrl-010-结构化-review-findings-与单轮处置) | [原切片](../specs/spike/controller-v1/spec.md)、[验证合同](../specs/spike/controller-v1/design.md) |
| `COCO-GH-001`～`004` | 随包交付的 `coco-github-setup` 交互式 GitHub 仓库基线保护与原生队列配置工具（含 R3 Esc 返回与 `--dry-run` 差异） | v1.0（M0–M1/M4） | 技术完成（`approved / complete`，候选 `28c4fc0`，待人工/远端验收） | 待同步 Issue；用户要求做成随包可重复终端工具及 M0–M1 授权 | [github-baseline.md](../specs/spike/github-baseline.md) | [原切片](../specs/spike/github-baseline-setup/spec.md)、[原设计](../specs/spike/github-baseline-setup/design.md) |
| `COCO-BETA-R1` | `0755/0700` 私有目录共用前置检查与启动四崩溃窗口槽位恢复不变式 | M0–M1 | 技术完成（`approved / complete`，候选 `28c4fc0`，待人工 `verified`） | 待同步 Issue；2026-12-05 M0–M1 授权（`CoCo-Neon-Design` R1） | [controller.md](../specs/spike/controller.md#coco-beta-r1-私有目录前置检查与启动崩溃窗口恢复不变式) | 见 [项目路线图](../project/roadmap.md) |
| `COCO-BETA-R2` | 结构化字段级输入错误、隐私值零回显与按命令只读契约自省（`command.contract`） | M0–M1 | 技术完成（`approved / complete`，候选 `28c4fc0`，待人工 `verified`） | 待同步 Issue；2026-12-05 M0–M1 授权（`CoCo-Neon-Design` R2） | [controller.md](../specs/spike/controller.md#coco-beta-r2-结构化字段级输入错误与按命令契约自省) | 见 [项目路线图](../project/roadmap.md) |
| `COCO-BETA-R3` | `delivery-mcp --help`、`daemon.health` 无歧义默认范围、`daemon.stop` 受控停机与 `setup` Esc/diff 收敛 | M0–M1 | 技术完成（`approved / complete`，候选 `28c4fc0`，待人工 `verified`） | 待同步 Issue；2026-12-05 M0–M1 授权（`CoCo-Neon-Design` R3） | [controller.md](../specs/spike/controller.md#coco-beta-r3-cli-与-mcp-运维入口收敛)、[github-baseline.md](../specs/spike/github-baseline.md) | 见 [项目路线图](../project/roadmap.md) |
| `COCO-BETA-R4`～`R7` | 本地验证终点、独立 Test/Develop 组合验收、macOS 受控代提交、`oracle_object_ref` 透传与内置 CLI 适配（`textproc` 本地结单） | M2 | 技术完成（`approved / complete`，候选 `41cc259`，待人工试用与 `verified`） | 待同步 Issue；2026-12-05 M2 授权（`CoCo-Neon-Design` R4–R7） | [controller.md](../specs/spike/controller.md#coco-beta-r4-本地独立组合验证与本地结单终点tier-1-completed_local) | [textproc 试用套件](../../examples/textproc/README.md)、[项目路线图](../project/roadmap.md) |
| `COCO-BETA-R8` | 意图派发 `task.dispatch`（单写者幂等/CLI 自启/原生 `host_action`）与零轮询事件等待 `project.wait` | M3 | 技术完成（`approved / complete`，候选 `fa105b5`，待人工试用与 `verified`） | 待同步 Issue；2026-12-05 M3 授权（`CoCo-Neon-Design` R8） | [controller.md](../specs/spike/controller.md#coco-beta-r8-意图派发与零轮询事件等待taskdispatch--projectwait) | 见 [项目路线图](../project/roadmap.md) |
| `COCO-BETA-R9` | 项目交付简报 `project.brief`（证据缺口与人类决定分离）与本地跨家审查回执绑定（`review.record_local`/`evaluate_local`） | M3 | 技术完成（`approved / complete`，候选 `fa105b5`，待人工试用与 `verified`） | 待同步 Issue；2026-12-05 M3 授权（`CoCo-Neon-Design` R9） | [controller.md](../specs/spike/controller.md#coco-beta-r9-项目交付简报与跨家审查来源绑定projectbrief--reviewrecord_local--reviewevaluate_local) | 见 [项目路线图](../project/roadmap.md) |
| `COCO-BETA-R10` | 资源配置热更新 `resources.update`、预演总览 `resources.overview` 与本机回环资源工作台控制台 `coco-console`（Claude Opus 5.5 UI） | M3 | 技术完成（`approved / complete`，候选 `fa105b5`，待人工试用与 `verified`） | 待同步 Issue；2026-12-05 M3 授权（`CoCo-Neon-Design` R10） | [resource-workbench.md](../specs/spike/resource-workbench.md#coco-beta-r10-热更新资源配置预演总览与本地资源工作台控制台resourcesupdate--resourcesoverview--coco-console) | 见 [项目路线图](../project/roadmap.md) |
| `COCO-BETA-R11` | 渐进式 GitHub 标准 PR/CI、原生 Merge Queue 高保障交付与候选发布门禁（`github.capabilities`、`coco-github-setup --tier`、`L2_pr_merge`/`L2_ready_pr`、`candidate.evaluate`） | M4 | 技术完成（`approved / complete`，候选 `c1bf8f6`，待人工试用、`verified` 与 `main`/Release 决策） | 待同步 Issue；2026-12-05 M4 授权（`CoCo-Neon-Design` R11） | [remote-delivery.md](../specs/spike/remote-delivery.md#coco-beta-r11-渐进式-github-标准-prci原生队列与候选发布门禁) | 见 [项目路线图](../project/roadmap.md) |
| `COCO-BETA-R12`～`R15` | Beta 2 首跑闭环：公开命令目录与完整契约、`resources.bootstrap_local` 本地真实探活、`doctor` 本地/远端分层、`coco-console` 真实集成修复（F04/F07/F09/F10）与随包首跑手册 | M5（Beta 2） | 技术完成（`approved / complete`，候选 `39d5c31`，二轮盲测已验收并转入 M6） | 待同步 Issue；2026-12-05 首轮外部用户盲测反馈 F01–F10 授权 | [onboarding-and-usability.md](../specs/spike/onboarding-and-usability.md) | 见 [项目路线图](../project/roadmap.md) |
| `COCO-BETA-R16`～`R19` | Beta 3 真实受管闭环打通：真实 Runner Oracle 冻结与可读透传、环境隔离 `verification.local`（`python_executable`/缺 `pytest` 恢复）、控制台差异预览解包与一次性 ticket 兑换、前置条件感知的 `next_actions` 与运维契约/文档对齐（关闭 C01–C10） | M6（Beta 3） | 技术完成（`approved / complete`，候选 `a65ef2f`，全量 872 项测试 `859 passed, 13 skipped`，待三轮盲测与人工 `verified`） | 待同步 Issue；2026-12-05 二轮外部用户盲测反馈 C01–C10 授权 | [onboarding-and-usability.md](../specs/spike/onboarding-and-usability.md#coco-beta-r16-真实-worker-oracle-冻结可读-oracle-透传与环境隔离的-verificationlocal关闭-c01c06c08) | 见 [项目路线图](../project/roadmap.md) |

## 原始需求快照索引（`sources/`）

`docs/requirements/sources/` 用于保存后续新增的不可变原始需求材料，默认不整目录读取，仅在命中索引时按需查阅。CoCo 既有 v1.0 权威基线与 2026-12-02 交接证据保留在原有路径以维系历史引用：

| 文件 | 来源与日期 | 适用范围 | 备注 |
| --- | --- | --- | --- |
| [Multi_Agent_Delivery_Requirements.md](../project/Multi_Agent_Delivery_Requirements.md) | CoCo v1.0 需求基线（2026-11-30） | 产品范围、MUST/SHOULD 与验收口径 | 保留原路径；仅补受管 frontmatter |
| [Multi_Agent_Delivery_Design.md](../project/Multi_Agent_Delivery_Design.md) | CoCo v1.0 系统设计基线（2026-11-30） | 架构、状态机、协议与工程门禁 | 保留原路径；仅补受管 frontmatter |
| [Continuation_Handoff.md](../project/Continuation_Handoff.md) | 换宿主交接快照（2026-12-02） | 历史演示仓状态、归档清单与授权边界 | 只读历史快照，配 [证据目录](../project/handoff/2026-12-02/README.md) |
