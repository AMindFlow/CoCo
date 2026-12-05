---
summary: 记录 CoCo 的长期产品定位、范围边界、领域术语、技术栈姿态、架构地图与文档权属。
read_when:
  - 首次了解 CoCo 的目标、范围边界或核心领域术语
  - 规划跨模块架构改动或确认模块与文档权属
  - 更新项目长期定位、技术栈或顶层架构地图
---

# 项目概述

> 本文件仅记录长期稳定的项目事实，保持精简，不记录短期进展或临时任务状态。

## 项目名片

- **项目名称**：`CoCo`
- **项目类型**：`本地多 Agent 软件交付协调工具`
- **核心简介**：由 Leader 协调独立执行与验证，使用 Controller 和 CLI/MCP 交付可验收的软件候选。

## 项目目标与价值

- 让用户在受支持的 Harness（如 Antigravity CLI `agy`、Codex CLI 等）中通过单一 Leader 对话入口驱动完整软件交付闭环：需求确认 → 独立 Test Oracle 与测试 → 隔离实现 → CI/Review 门禁 → Candidate 冻结 → 人工验收与同字节发布。
- 以“角色 Skill + 轻量独立本地 Controller daemon + CLI/MCP + 可拆卸 Harness 适配器”的宿主中立架构，将状态机、并发名额、确定性门禁、证据留存与崩溃恢复交给程序，把需求理解、架构决策与语义验收留给 Leader 与人类。

## 范围边界

- **范围内**：单设备单 authority 本地 daemon 多项目并行协调、SQLite/CAS 持久化、资源配置读取与热加载/有序 fallback、独占 worktree 与受控 CLI Runner、可配置 SDD 工作流档案接入、本地与 GitHub PR/CI/Review/Merge Queue/Candidate/Release 工程闭环、私有加密交接与恢复。
- **范围外（v1.0 基线）**：重造 IDE 或聊天前端、远端多设备并发写 authority、强制跨 OS 用户的全自动沙箱隔离承诺、无人工批准的自动合并/发布/权限变更、M5 远期扩展。
- **双层边界**：本仓库文档规范治理 CoCo 自身开发；CoCo 作为产品管理下游项目时，按目标项目各自的规则、Spec Profile 与资源策略运行，两者版本与兼容边界独立维护。

## 领域术语

| 术语 | 定义 |
| --- | --- |
| Leader / Test / Integrate / Develop | 四类与模型和 Harness 解耦的交付角色。 |
| Controller (`deliveryd`) | 单用户本地权威服务，持有 SQLite、CAS 对象、名额与确定性门禁。 |
| Oracle | 由独立 Test 依据规格与公开契约制定的前置判定依据，须经 Leader 复核后才允许实质实现。 |
| Candidate | 冻结了确切源码提交、构建输入、独立测试/审查证据及报告的待人工验收候选；正式发布须与之字节一致。 |
| `UNKNOWN` 对账 | 外部写入或进程状态不明时的阻断态；必须只读核验原操作后才能结清，严禁盲目重放或释放写者。 |
| `complete` vs `verified` | 代理技术交付最高为 `complete`；只有人类项目所有者可设为 `verified` 并批准晋升与发布。 |

## 技术姿态与架构地图

- **技术栈基线**：`Python 3.12+ / asyncio / SQLite / MCP Python SDK / pytest & hypothesis`（包名 `coco-delivery`，入口命令 `deliveryctl`、`deliveryd`、`delivery-mcp`、`coco-github-setup`）。
- **主要目录与模块边界**：
  - `controller/`：核心状态机、SQLite/CAS 存储、资源调度、规格解析（`specs.py`）、受控进程 Runner、GitHub 工程流与恢复内核。
  - `cli/`：`deliveryctl` 与 `coco-github-setup` 终端入口（共用同一内核）。
  - `mcp/` 与 `mcp_facade.py`：轻量 stdio MCP 门面，通过本机受控 IPC 调用 `deliveryd`。
  - `adapters/`：GitHub、Codex Review 契约模板等外部适配器边界。
  - `skills/`：打包随产品分发的四角色 Skill 与流程规范。
  - `examples/cli-worker/`：用户自定义 CLI Worker 接入样例。
  - `tests/`：单元、契约、属性测试与隔离真机集成测试。

## 文档权属

- 项目路线图（阶段进度表）：[项目路线图](roadmap.md)
- 项目动态基线：[当前状态](current-state.md)
- 需求入口与原始快照索引：[需求总览](../requirements/overview.md)
- 规格文档目录：[规格目录规则](../specs/AGENTS.md)
- 开发与交付流程：[SDD 流程](../workflow/sdd.md)、[GitHub Flow](../workflow/git.md)、[权限与人工硬门槛](../workflow/security.md)、[交付协作](../workflow/delivery.md)
- v1.0 产品设计基线与运行手册：[需求规格](Multi_Agent_Delivery_Requirements.md)、[系统设计](Multi_Agent_Delivery_Design.md)、[实现交接](Implementation_Handoff.md)、[本地运行](Local_Runtime.md)
- 代理治理规范：`docs/.agent/conventions/`
